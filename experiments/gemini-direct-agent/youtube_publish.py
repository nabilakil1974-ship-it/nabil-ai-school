"""Lesson videos on the Nabil Akil YouTube channel, and the platform's video library.

Flow: «🎬 إنتاج فيديو للدرس» makes the MP4 (lesson_video.py) -> it is uploaded to the channel with the YouTube Data API
(OAuth 2.0, granted ONCE by the channel owner; no Google password is asked or kept) -> added to the playlists of its subject
and of its grade (created if missing) -> saved in lesson_videos (link, YouTube id, lesson, subject, grade, track) -> shown in
the lesson («شاهد فيديو الدرس») and in the library (/videos), played from YouTube (the MP4 is not stored twice).
Safe from duplicates: one video per lesson version (lesson id + language + a hash of its script); a failed upload keeps the
MP4 and its error for a retry, and a video already on YouTube is never uploaded again.
Note (YouTube's rule): videos uploaded by an API project that has not passed YouTube's audit are locked private by YouTube;
they become public once the project is approved (https://support.google.com/youtube/contact/yt_api_form)."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
from sqlalchemy import Column, DateTime, Integer, String, Table, Text, UniqueConstraint, insert, select, update

import accounts

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/youtube/v3"
UPLOAD = "https://www.googleapis.com/upload/youtube/v3/videos"
SCOPES = "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube"
CHANNEL_HANDLE = os.getenv("NABIL_YOUTUBE_HANDLE", "@nabilakil8708").lower()

SUBJECT_AR = {"math": "الرياضيات", "physics": "الفيزياء", "chemistry": "الكيمياء", "biology": "علوم الحياة", "science": "العلوم"}
GRADE_AR = {7: "الصف السابع", 8: "الصف الثامن", 9: "الصف التاسع", 10: "الأول ثانوي", 11: "الثاني ثانوي", 12: "الثالث ثانوي"}
TRACK_AR = {"LS": "علوم الحياة", "GS": "العلوم العامة", "SE": "الاجتماع والاقتصاد", "EC": "الاجتماع والاقتصاد", "LH": "الآداب والإنسانيات"}

yt_auth = Table(
    "youtube_auth", accounts.metadata,
    Column("id", Integer, primary_key=True),
    Column("channel_id", String(64), nullable=False),
    Column("channel_title", String(200)),
    Column("handle", String(100)),
    Column("refresh_token", Text, nullable=False),
    Column("created_at", DateTime(timezone=True)),
)
lesson_videos = Table(
    "lesson_videos", accounts.metadata,
    Column("id", Integer, primary_key=True),
    Column("version_key", String(80), nullable=False),          # lesson id | lang | script hash  (one video per lesson version)
    Column("lesson_id", String(80), nullable=False),
    Column("board_lang", String(4)),
    Column("title", String(200), nullable=False),
    Column("lesson_title", String(200)),
    Column("subject", String(40)),
    Column("grade", Integer),
    Column("track", String(10)),
    Column("youtube_id", String(32)),
    Column("privacy", String(20)),
    Column("playlists", Text, default="[]"),
    Column("status", String(20), nullable=False),               # uploading | done | failed | imported
    Column("error", Text, default=""),
    Column("mp4_path", Text, default=""),
    Column("created_at", DateTime(timezone=True)),
    UniqueConstraint("version_key", name="uq_lesson_video_version"),
)


class YouTubeError(RuntimeError):
    pass


def configured() -> bool:
    return bool(os.getenv("YOUTUBE_CLIENT_ID") and os.getenv("YOUTUBE_CLIENT_SECRET"))


def redirect_uri(base: str) -> str:
    return base.rstrip("/") + "/api/youtube/callback"


def _state_key() -> bytes:
    return (os.getenv("NABIL_ADMIN_TOKEN", "") + "|" + os.getenv("YOUTUBE_CLIENT_SECRET", "")).encode()


def make_state() -> str:
    t = str(int(time.time()))
    return t + "." + hmac.new(_state_key(), t.encode(), hashlib.sha256).hexdigest()[:24]


def check_state(state: str) -> bool:
    try:
        t, sig = state.split(".", 1)
        return (time.time() - int(t) < 900) and hmac.compare_digest(sig, hmac.new(_state_key(), t.encode(), hashlib.sha256).hexdigest()[:24])
    except Exception:
        return False


def auth_link(base: str) -> str:
    from urllib.parse import urlencode
    return AUTH_URL + "?" + urlencode({"client_id": os.getenv("YOUTUBE_CLIENT_ID", ""), "redirect_uri": redirect_uri(base),
                                       "response_type": "code", "scope": SCOPES, "access_type": "offline", "prompt": "consent",
                                       "include_granted_scopes": "true", "state": make_state()})


def version_key(lesson_id: str, lang: str, script: Dict[str, Any], voice: str = "gemini", trial: bool = False) -> str:
    """One video per lesson version, voice and kind: the Gemini-voiced lesson is published even if a test with Rami's voice was."""
    h = hashlib.sha256(json.dumps(script.get("sections") or [], ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]
    tail = ("" if voice == "gemini" else "|" + voice) + ("|trial" if trial else "")
    return f"{lesson_id}|{lang}|{h}{tail}"[:80]


def metadata_for(item: Dict[str, Any], script: Dict[str, Any]) -> Dict[str, Any]:
    """Title, description and playlists from the lesson's own data in the library (no AI guessing)."""
    subj = SUBJECT_AR.get(item.get("subject", ""), item.get("subject", ""))
    grade = GRADE_AR.get(int(item.get("grade") or 0), f"الصف {item.get('grade')}")
    track = TRACK_AR.get(item.get("track") or "", "")
    name = item.get("ar") or item.get("en") or script.get("title") or ""
    title = f"{subj} — {grade}{' ' + track if track else ''} — {name}"
    if item.get("en") and item.get("en") not in title:
        title += f" | {item['en']}"
    goals = "\n".join("• " + str(g) for g in (script.get("goals") or [])[:4])
    summary = "\n".join("• " + str(g) for g in (script.get("summary") or [])[:6])
    desc = (f"درس {name} — {subj}، {grade}{' (' + track + ')' if track else ''}، وفق المنهج اللبناني.\n"
            f"شرح الأستاذ نبيل عقيل على منصة NABIL AI، بصوت الأستاذ نبيل الرقمي.\n\n"
            + (f"بنهاية الدرس رح تعرف:\n{goals}\n\n" if goals else "") + (f"الخلاصة:\n{summary}\n\n" if summary else "")
            + "NABIL AI — منصة الأستاذ نبيل عقيل التعليمية.\n#NABIL_AI #" + re.sub(r"\s+", "_", subj))
    playlists = [f"{subj} — NABIL AI", f"{grade} — NABIL AI"]
    if track:
        playlists.append(f"{grade} {track} — NABIL AI")
    return {"title": title[:100], "description": desc[:4900], "playlists": playlists,
            "tags": [x for x in ("NABIL AI", "نبيل عقيل", subj, grade, track, name, item.get("en") or "") if x][:12]}


class YouTube:
    def __init__(self, store: accounts.Store, transport: Optional[httpx.BaseTransport] = None):
        accounts.metadata.create_all(store.engine, tables=[yt_auth, lesson_videos])
        self.store, self.transport = store, transport
        self._token: Dict[str, Any] = {}

    def _client(self, timeout: float = 60) -> httpx.Client:
        return httpx.Client(timeout=timeout, transport=self.transport)

    # ---------- the one-time link with the channel ----------
    def connected(self) -> Optional[Dict[str, Any]]:
        with self.store.engine.connect() as c:
            r = c.execute(select(yt_auth).order_by(yt_auth.c.id.desc())).mappings().first()
        return dict(r) if r else None

    def connect(self, code: str, base: str) -> Dict[str, Any]:
        with self._client() as h:
            r = h.post(TOKEN_URL, data={"code": code, "client_id": os.getenv("YOUTUBE_CLIENT_ID", ""), "client_secret": os.getenv("YOUTUBE_CLIENT_SECRET", ""),
                                        "redirect_uri": redirect_uri(base), "grant_type": "authorization_code"})
            tok = r.json()
            if r.status_code != 200 or not tok.get("access_token"):
                raise YouTubeError("ما قدرت كمّل الربط: " + str(tok.get("error_description") or tok.get("error") or r.status_code))
            granted = set((tok.get("scope") or SCOPES).split())
            missing = [x for x in SCOPES.split() if x not in granted]
            if missing:
                raise YouTubeError("ما علّمت على كل المربّعات بصفحة Google. ارجع للربط وعلّم على المربّعين "
                                   "(إدارة حساب YouTube + رفع الفيديوهات)، أو «تحديد الكل»، بعدين «متابعة».")
            if not tok.get("refresh_token"):
                raise YouTubeError("Google ما أعطت صلاحية دائمة. جرّب الربط مرة تانية.")
            me = h.get(API + "/channels", params={"part": "snippet", "mine": "true"}, headers={"Authorization": "Bearer " + tok["access_token"]}).json()
        items = me.get("items") or []
        if not items:
            raise YouTubeError("هالحساب ما إلو قناة يوتيوب.")
        ch = items[0]; sn = ch.get("snippet") or {}
        handle = (sn.get("customUrl") or "").lower()
        if CHANNEL_HANDLE and handle and handle != CHANNEL_HANDLE:
            raise YouTubeError(f"هيدي قناة {sn.get('title')} ({handle})، مش قناة الأستاذ نبيل ({CHANNEL_HANDLE}). اختار الحساب الصحيح.")
        with self.store.engine.begin() as c:
            c.execute(yt_auth.delete())
            c.execute(insert(yt_auth).values(channel_id=ch["id"], channel_title=sn.get("title", ""), handle=handle,
                                             refresh_token=tok["refresh_token"], created_at=accounts.now()))
        self._token = {"access_token": tok["access_token"], "until": time.time() + int(tok.get("expires_in", 3000)) - 60}
        return {"channel": sn.get("title", ""), "handle": handle}

    def _access(self) -> str:
        if self._token.get("until", 0) > time.time():
            return self._token["access_token"]
        a = self.connected()
        if not a:
            raise YouTubeError("قناة يوتيوب مش مربوطة بعد.")
        with self._client() as h:
            r = h.post(TOKEN_URL, data={"refresh_token": a["refresh_token"], "client_id": os.getenv("YOUTUBE_CLIENT_ID", ""),
                                        "client_secret": os.getenv("YOUTUBE_CLIENT_SECRET", ""), "grant_type": "refresh_token"})
        tok = r.json()
        if r.status_code != 200 or not tok.get("access_token"):
            raise YouTubeError("الربط مع يوتيوب انتهى أو انسحب. اربط القناة من جديد.")
        self._token = {"access_token": tok["access_token"], "until": time.time() + int(tok.get("expires_in", 3000)) - 60}
        return self._token["access_token"]

    def _api(self, method: str, path: str, **kw) -> Dict[str, Any]:
        with self._client() as h:
            r = h.request(method, API + path, headers={"Authorization": "Bearer " + self._access()}, **kw)
        if r.status_code >= 400:
            try:
                e = r.json().get("error", {})
                reason = (e.get("errors") or [{}])[0].get("reason", "") or e.get("status", "")
                msg = e.get("message", "")
            except Exception:
                reason, msg = "", r.text[:200]
            if reason in ("quotaExceeded", "uploadLimitExceeded", "rateLimitExceeded"):
                raise YouTubeError("وصلنا حدّ يوتيوب اليومي. بيرجع يجرّب بكرا.")
            raise YouTubeError(f"يوتيوب رفض الطلب ({r.status_code} {reason}): {msg[:160]}")
        return r.json() if r.content else {}

    # ---------- playlists ----------
    def playlist_id(self, title: str, cache: Dict[str, str]) -> str:
        if not cache:
            page = None
            while True:
                d = self._api("GET", "/playlists", params={"part": "snippet", "mine": "true", "maxResults": 50, **({"pageToken": page} if page else {})})
                for p in d.get("items") or []:
                    cache[p["snippet"]["title"]] = p["id"]
                page = d.get("nextPageToken")
                if not page:
                    break
            cache.setdefault("__loaded__", "1")
        if title in cache:
            return cache[title]
        p = self._api("POST", "/playlists", params={"part": "snippet,status"},
                      json={"snippet": {"title": title, "description": "دروس NABIL AI — الأستاذ نبيل عقيل", "defaultLanguage": "ar"},
                            "status": {"privacyStatus": "public"}})
        cache[title] = p["id"]
        return p["id"]

    def add_to_playlists(self, video_id: str, titles: List[str]) -> List[str]:
        cache: Dict[str, str] = {}
        done = []
        for t in titles:
            pid = self.playlist_id(t, cache)
            self._api("POST", "/playlistItems", params={"part": "snippet"},
                      json={"snippet": {"playlistId": pid, "resourceId": {"kind": "youtube#video", "videoId": video_id}}})
            done.append(t)
        return done

    # ---------- upload ----------
    def upload_file(self, path: Path, meta: Dict[str, Any], ctype: str = "video/mp4") -> Dict[str, Any]:
        body = {"snippet": {"title": meta["title"], "description": meta["description"], "tags": meta["tags"], "categoryId": "27",
                            "defaultLanguage": "ar", "defaultAudioLanguage": "ar"},
                "status": {"privacyStatus": "public", "selfDeclaredMadeForKids": False, "containsSyntheticMedia": True,
                           "embeddable": True}}
        size = path.stat().st_size
        with self._client(timeout=600) as h:
            r = h.post(UPLOAD, params={"uploadType": "resumable", "part": "snippet,status"}, json=body,
                       headers={"Authorization": "Bearer " + self._access(), "X-Upload-Content-Type": ctype,
                                "X-Upload-Content-Length": str(size)})
            if r.status_code >= 400 or not r.headers.get("location"):
                raise YouTubeError(f"يوتيوب ما قبل يبلّش الرفع ({r.status_code}): {r.text[:200]}")
            with open(path, "rb") as f:
                up = h.put(r.headers["location"], content=f.read(), headers={"Content-Type": ctype, "Authorization": "Bearer " + self._access()})
            if up.status_code not in (200, 201):
                raise YouTubeError(f"الرفع ما كمل ({up.status_code}): {up.text[:200]}")
            return up.json()

    def publish(self, path: Path, item: Dict[str, Any], script: Dict[str, Any], lang: str, voice: str = "gemini",
                trial: bool = False) -> Dict[str, Any]:
        """Upload once per lesson version; returns the saved row. Retrying a failed one resumes from where it failed.
        A trial (first steps only) goes up titled «تجربة», outside the playlists and the lesson library."""
        key = version_key(item["id"], lang, script, voice, trial)
        meta = metadata_for(item, script)
        if trial:
            meta = {**meta, "title": ("تجربة — " + meta["title"])[:100], "playlists": []}
        with self.store.engine.begin() as c:
            row = c.execute(select(lesson_videos).where(lesson_videos.c.version_key == key)).mappings().first()
            if row and row["youtube_id"] and row["status"] in ("done", "trial"):
                return dict(row)                                   # already on YouTube: never uploaded twice
            vals = dict(lesson_id=item["id"], board_lang=lang, title=meta["title"], lesson_title=item.get("ar") or item.get("en"),
                        subject=item.get("subject"), grade=item.get("grade"), track=item.get("track") or "", status="uploading",
                        error="", mp4_path=str(path))
            if row:
                c.execute(update(lesson_videos).where(lesson_videos.c.id == row["id"]).values(**vals))
                yid = row["youtube_id"]
            else:
                c.execute(insert(lesson_videos).values(version_key=key, created_at=accounts.now(), playlists="[]", **vals))
                yid = None
        try:
            if not yid:                                            # the file goes up only if it is not on YouTube yet
                v = self.upload_file(path, meta)
                yid = v["id"]
                privacy = (v.get("status") or {}).get("privacyStatus", "")
                with self.store.engine.begin() as c:
                    c.execute(update(lesson_videos).where(lesson_videos.c.version_key == key).values(youtube_id=yid, privacy=privacy))
            lists = self.add_to_playlists(yid, meta["playlists"])
            with self.store.engine.begin() as c:
                c.execute(update(lesson_videos).where(lesson_videos.c.version_key == key).values(status="trial" if trial else "done", playlists=json.dumps(lists, ensure_ascii=False)))
        except Exception as exc:
            with self.store.engine.begin() as c:
                c.execute(update(lesson_videos).where(lesson_videos.c.version_key == key).values(status="failed", error=str(exc)[:500]))
            raise
        return self.video(key)

    def publish_board(self, path: Path, key: str, title: str, ctype: str) -> Dict[str, Any]:
        """A video made on the phone from an explanation on the main board (any lesson, any subject): uploaded once per file."""
        name = (title or "شرح على اللوح").strip()[:80]
        meta = {"title": ("NABIL AI — " + name)[:100],
                "description": (f"«{name}» — شرح الأستاذ نبيل الرقمي على لوح منصة NABIL AI، بصوت الأستاذ نبيل الرقمي.\n\n"
                                "NABIL AI — منصة الأستاذ نبيل عقيل التعليمية.\n#NABIL_AI")[:4900],
                "playlists": ["شرح على اللوح — NABIL AI"], "tags": ["NABIL AI", "نبيل عقيل", "شرح", name[:40]]}
        with self.store.engine.begin() as c:
            row = c.execute(select(lesson_videos).where(lesson_videos.c.version_key == key)).mappings().first()
            if row and row["youtube_id"] and row["status"] == "done":
                return dict(row)
            vals = dict(lesson_id=key[:80], board_lang="", title=meta["title"], lesson_title=name, subject="board", grade=None, track="",
                        status="uploading", error="", mp4_path=str(path))
            if row:
                c.execute(update(lesson_videos).where(lesson_videos.c.id == row["id"]).values(**vals)); yid = row["youtube_id"]
            else:
                c.execute(insert(lesson_videos).values(version_key=key, created_at=accounts.now(), playlists="[]", **vals)); yid = None
        try:
            if not yid:
                v = self.upload_file(path, meta, ctype)
                yid = v["id"]
                with self.store.engine.begin() as c:
                    c.execute(update(lesson_videos).where(lesson_videos.c.version_key == key).values(youtube_id=yid, privacy=(v.get("status") or {}).get("privacyStatus", "")))
            lists = self.add_to_playlists(yid, meta["playlists"])
            with self.store.engine.begin() as c:
                c.execute(update(lesson_videos).where(lesson_videos.c.version_key == key).values(status="done", playlists=json.dumps(lists, ensure_ascii=False)))
        except Exception as exc:
            with self.store.engine.begin() as c:
                c.execute(update(lesson_videos).where(lesson_videos.c.version_key == key).values(status="failed", error=str(exc)[:500]))
            raise
        return self.video(key)

    def video(self, key: str) -> Dict[str, Any]:
        with self.store.engine.connect() as c:
            return dict(c.execute(select(lesson_videos).where(lesson_videos.c.version_key == key)).mappings().first())

    # ---------- library ----------
    def videos(self, lesson_id: str = "") -> List[Dict[str, Any]]:
        q = (select(lesson_videos).where(lesson_videos.c.youtube_id.isnot(None) & (lesson_videos.c.status != "trial")
                                         & (lesson_videos.c.status != "uploading") & (lesson_videos.c.status != "failed"))
             .order_by(lesson_videos.c.id.desc()))
        if lesson_id:
            q = q.where(lesson_videos.c.lesson_id == lesson_id)
        with self.store.engine.connect() as c:
            rows = [dict(r) for r in c.execute(q).mappings()]
        seen, out = set(), []
        for r in rows:                                             # newest video per lesson first; the others stay listed after
            r["url"] = "https://www.youtube.com/watch?v=" + r["youtube_id"]
            r["embed"] = "https://www.youtube-nocookie.com/embed/" + r["youtube_id"]
            r.pop("mp4_path", None); r.pop("error", None)
            r["created_at"] = r["created_at"].isoformat() if r.get("created_at") else ""
            r["latest"] = r["lesson_id"] not in seen
            seen.add(r["lesson_id"])
            out.append(r)
        return out

    def import_channel(self, lessons: List[Dict[str, Any]]) -> Dict[str, Any]:
        """The channel's existing videos are linked to a lesson only when its title names that lesson exactly."""
        ch = self._api("GET", "/channels", params={"part": "contentDetails", "mine": "true"})
        uploads = (((ch.get("items") or [{}])[0].get("contentDetails") or {}).get("relatedPlaylists") or {}).get("uploads")
        if not uploads:
            return {"seen": 0, "linked": 0}
        def norm(s):
            return re.sub(r"[\sً-ْـ:—\-|،,.()]+", " ", str(s or "").lower()).strip()
        names = [(norm(l.get("ar")), norm(l.get("en")), l) for l in lessons]
        page, seen, linked = None, 0, 0
        while True:
            d = self._api("GET", "/playlistItems", params={"part": "snippet,status", "playlistId": uploads, "maxResults": 50, **({"pageToken": page} if page else {})})
            for it in d.get("items") or []:
                seen += 1
                sn = it.get("snippet") or {}
                vid = (sn.get("resourceId") or {}).get("videoId")
                t = " " + norm(sn.get("title")) + " "
                found = [(n, l) for a, e, l in names for n in (a, e) if n and len(n) > 5 and (" " + n + " ") in t]
                # whole words only, and the longest lesson name wins ("المجموعات" is not "المجموعات الوظيفية")
                found = [(n, l) for n, l in found if not any(n != m and n in m for m, _ in found)]
                hits = [l for _, l in found]
                if not vid or len({h["id"] for h in hits}) != 1:      # unclear: not linked (no guessing)
                    continue
                l = hits[0]
                key = f"yt|{vid}"
                with self.store.engine.begin() as c:
                    if c.execute(select(lesson_videos.c.id).where(lesson_videos.c.youtube_id == vid)).first():
                        continue
                    c.execute(insert(lesson_videos).values(version_key=key, lesson_id=l["id"], board_lang="", title=sn.get("title", "")[:200],
                                                           lesson_title=l.get("ar"), subject=l.get("subject"), grade=l.get("grade"),
                                                           track=l.get("track") or "", youtube_id=vid,
                                                           privacy=(it.get("status") or {}).get("privacyStatus", ""),
                                                           playlists="[]", status="imported", created_at=accounts.now()))
                    linked += 1
            page = d.get("nextPageToken")
            if not page:
                break
        return {"seen": seen, "linked": linked}
