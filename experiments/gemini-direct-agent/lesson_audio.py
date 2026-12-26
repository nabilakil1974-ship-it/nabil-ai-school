"""Lessons read once by Gemini's voice and kept: every step that Nabil says on the board is turned into audio one time
(Gemini TTS, free tier), saved as a small MP3 in the database, and played to every student who opens the lesson.
Nothing is generated while a student waits: a step without saved audio is read by Rami's free voice as before.

The admin starts a lesson from /voice-lessons; the job goes step by step, waits when Google's free per-minute limit is
reached, and stops cleanly (resumable) when the daily free limit is reached. A step is served only if its text is still
the text of the lesson's current script (a rewritten lesson is never played with old audio)."""
from __future__ import annotations

import asyncio
import hashlib
import os
import re
import time
from typing import Any, Callable, Dict, List, Optional

from sqlalchemy import Column, DateTime, Integer, LargeBinary, String, Table, UniqueConstraint, select, delete, insert

import accounts

MODEL = os.getenv("NABIL_GEMINI_TTS_MODEL", "gemini-3.8-flash-tts")
VOICE = os.getenv("NABIL_GEMINI_TTS_VOICE", "Charon")
# The text is sent alone: an instruction put before it («اقرأ بصوت…») was read aloud with the lesson.
# AUDIO_VERSION is part of each step's key, so audio made with the old prompt is never played and is made again.
AUDIO_VERSION = "v2-plain"
SAMPLE_RATE = 24000

lesson_audio = Table(
    "lesson_audio", accounts.metadata,
    Column("id", Integer, primary_key=True),
    Column("lesson_id", String(80), nullable=False),
    Column("board_lang", String(4), nullable=False),
    Column("sec", Integer, nullable=False),
    Column("step", Integer, nullable=False),
    Column("text_hash", String(20), nullable=False),
    Column("voice", String(40), nullable=False),
    Column("mp3", LargeBinary, nullable=False),
    Column("seconds", Integer, nullable=False, default=0),
    Column("created_at", DateTime(timezone=True)),
    UniqueConstraint("lesson_id", "board_lang", "sec", "step", name="uq_lesson_audio_step"),
)


class LimitReached(Exception):
    """Google's free limit for today is used up: the job stops and can be resumed later."""


def spoken(text: str) -> str:
    """What is read aloud: no LaTeX or formatting marks, fractions and units in words."""
    s = str(text or "")
    s = re.sub(r"\\[dt]?frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}", r"\1 على \2", s)
    s = re.sub(r"\\sqrt\s*\{([^{}]*)\}", r" جذر \1 ", s)
    s = re.sub(r"\\(?:text|mathrm|mathbf|operatorname)\s*\{([^{}]*)\}", r"\1", s)
    s = re.sub(r"\\(?:times|cdot)", "×", s)
    s = re.sub(r"\\[a-zA-Z]+", " ", s)
    s = re.sub(r"\\\(|\\\)|\\\[|\\\]|\$+|[{}\\*_`#]", " ", s)
    s = re.sub(r"(\d)\s*cm\b", r"\1 سنتيمتر", s)
    s = re.sub(r"(\d)\s*/\s*(\d)", r"\1 على \2", s)
    return re.sub(r"\s+", " ", s).strip()


def text_hash(text: str) -> str:
    return hashlib.sha256((AUDIO_VERSION + "|" + spoken(text)).encode("utf-8")).hexdigest()[:20]


def mp3_of(pcm: bytes, rate: int = SAMPLE_RATE) -> bytes:
    import lameenc
    enc = lameenc.Encoder()
    enc.set_bit_rate(48)
    enc.set_in_sample_rate(rate)
    enc.set_channels(1)
    enc.set_quality(5)
    return bytes(enc.encode(pcm) + enc.flush())


async def gemini_pcm(api_key: str, text: str) -> bytes:
    """One step read by Gemini TTS: raw 16-bit mono PCM at 24 kHz."""
    from google import genai
    from google.genai import types
    client = genai.Client(api_key=api_key)
    resp = await client.aio.models.generate_content(
        model=MODEL, contents=text,
        config=types.GenerateContentConfig(
            response_modalities=["AUDIO"],
            speech_config=types.SpeechConfig(voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=VOICE)))))
    for part in resp.candidates[0].content.parts:
        if getattr(part, "inline_data", None) and part.inline_data.data:
            return part.inline_data.data
    raise RuntimeError("no audio in the answer")


OPENROUTER_TTS_MODEL = os.getenv("NABIL_CLASS_TTS_MODEL", "google/gemini-3.8-flash-tts")


async def openrouter_pcm(api_key: str, text: str, info: Optional[dict] = None) -> bytes:
    """The same Gemini voice, paid through OpenRouter (prepaid credit on a key with its own spend limit): 16-bit mono PCM 24 kHz."""
    import httpx
    async with httpx.AsyncClient(timeout=40) as c:
        r = await c.post("https://openrouter.ai/api/v1/audio/speech",
                         headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json",
                                  "HTTP-Referer": "https://nabil-one-assistant-trial.onrender.com", "X-Title": "NABIL AI"},
                         json={"model": OPENROUTER_TTS_MODEL, "input": text, "voice": VOICE, "response_format": "pcm"})
    if r.status_code != 200 or not r.content:
        raise RuntimeError(f"openrouter tts {r.status_code}: {r.text[:200]}")
    if info is not None:                                      # the number under which OpenRouter keeps the exact cost of this sound
        info["gen"] = r.headers.get("x-generation-id", "")
    data = r.content
    if data[:4] == b"RIFF":                                   # a WAV wrapper: keep only its PCM samples
        i = data.find(b"data")
        data = data[i + 8:] if i > 0 else data[44:]
    return data


def _is_limit(exc: Exception) -> str:
    t = str(exc)
    if "429" in t or "RESOURCE_EXHAUSTED" in t or "quota" in t.lower():
        return "day" if re.search(r"per ?day|PerDay|daily", t, re.I) else "minute"
    return ""


class LessonAudio:
    def __init__(self, store: accounts.Store, synth: Callable[[str], "asyncio.Future"]):
        accounts.metadata.create_all(store.engine, tables=[lesson_audio])
        self.store, self.synth = store, synth          # synth(text) -> PCM bytes
        self.jobs: Dict[str, Dict[str, Any]] = {}

    @staticmethod
    def steps(script: Dict[str, Any]) -> List[Dict[str, Any]]:
        out = []
        for si, sec in enumerate(script.get("sections") or []):
            for i, st in enumerate(sec.get("steps") or []):
                if spoken(st.get("say")):
                    out.append({"sec": si, "step": i, "say": st["say"]})
        return out

    def have(self, lesson_id: str, lang: str) -> Dict[tuple, str]:
        with self.store.engine.connect() as c:
            rows = c.execute(select(lesson_audio.c.sec, lesson_audio.c.step, lesson_audio.c.text_hash)
                             .where((lesson_audio.c.lesson_id == lesson_id) & (lesson_audio.c.board_lang == lang))).all()
        return {(r[0], r[1]): r[2] for r in rows}

    def get(self, script: Dict[str, Any], lesson_id: str, lang: str, sec: int, step: int) -> Optional[bytes]:
        try:
            say = script["sections"][sec]["steps"][step]["say"]
        except (KeyError, IndexError, TypeError):
            return None
        with self.store.engine.connect() as c:
            r = c.execute(select(lesson_audio.c.mp3, lesson_audio.c.text_hash).where(
                (lesson_audio.c.lesson_id == lesson_id) & (lesson_audio.c.board_lang == lang)
                & (lesson_audio.c.sec == sec) & (lesson_audio.c.step == step))).first()
        return bytes(r[0]) if r and r[1] == text_hash(say) else None

    def status(self, script: Dict[str, Any], lesson_id: str, lang: str) -> Dict[str, Any]:
        st, have = self.steps(script), self.have(lesson_id, lang)
        done = [s for s in st if have.get((s["sec"], s["step"])) == text_hash(s["say"])]
        job = self.jobs.get(f"{lesson_id}|{lang}") or {}
        return {"total": len(st), "done": len(done), "running": job.get("running", False), "message": job.get("message", ""),
                "steps": [{**s, "spoken": spoken(s["say"]), "ready": s in done} for s in st]}

    async def generate(self, script: Dict[str, Any], lesson_id: str, lang: str, minute_waits: int = 6) -> str:
        """Returns "done", "limit" (Google's free limit for today is used up) or "error"."""
        key = f"{lesson_id}|{lang}"
        job = self.jobs.setdefault(key, {})
        if job.get("running"):
            return "busy"
        job.update(running=True, message="عم ولّد الصوت…")
        result = "error"
        try:
            have = self.have(lesson_id, lang)
            todo = [s for s in self.steps(script) if have.get((s["sec"], s["step"])) != text_hash(s["say"])]
            for n, s in enumerate(todo, 1):
                waits = 0
                while True:
                    try:
                        pcm = await self.synth(spoken(s["say"]))
                        break
                    except Exception as exc:
                        kind = _is_limit(exc)
                        if kind == "minute" and waits < minute_waits:
                            waits += 1
                            job["message"] = "الحصة المجانية بالدقيقة — عم إنطر شوي وكمّل…"
                            await asyncio.sleep(35)
                            continue
                        if kind:
                            raise LimitReached() from exc
                        raise
                mp3 = mp3_of(pcm)
                with self.store.engine.begin() as c:
                    c.execute(delete(lesson_audio).where(
                        (lesson_audio.c.lesson_id == lesson_id) & (lesson_audio.c.board_lang == lang)
                        & (lesson_audio.c.sec == s["sec"]) & (lesson_audio.c.step == s["step"])))
                    c.execute(insert(lesson_audio).values(lesson_id=lesson_id, board_lang=lang, sec=s["sec"], step=s["step"],
                                                          text_hash=text_hash(s["say"]), voice=f"{MODEL}/{VOICE}", mp3=mp3,
                                                          seconds=len(pcm) // (2 * SAMPLE_RATE), created_at=accounts.now()))
                job["message"] = f"عم ولّد الصوت… {n} من {len(todo)}"
            job["message"] = "✅ خلص: كل خطوات الدرس صار إلها صوت محفوظ."
            result = "done"
        except LimitReached:
            result = "limit"
            job["message"] = "وقفت: خلصت الحصة المجانية لليوم. اللي انعمل محفوظ؛ كبوس «ولّد» بكرا ليكمّل من مطرح ما وقف."
        except Exception as exc:
            job["message"] = "صار خطأ بتوليد الصوت: " + type(exc).__name__ + " — " + str(exc)[:160]
        finally:
            job["running"] = False
        return result

    async def generate_many(self, lessons: List[Dict[str, Any]], lang: str, get_script) -> None:
        """A whole list (e.g. grade 9 and grade 12 maths) lesson after lesson; stops for the day at Google's free limit and
        goes on from the same place next time (finished lessons are skipped, nothing is made twice)."""
        q = self.jobs.setdefault("queue", {})
        if q.get("running"):
            return
        q.update(running=True, done=0, total=len(lessons), message="عم ولّد صوت الدروس…")
        try:
            for n, item in enumerate(lessons, 1):
                q["message"] = f"الدرس {n} من {len(lessons)}: {item.get('ar', '')}"
                try:
                    script = await get_script(item["id"], lang)
                except Exception as exc:
                    if _is_limit(exc):
                        q["message"] = f"وقفت عند الدرس {n}: خلصت الحصة المجانية لليوم. بيكمّل لحالو بكرا."
                        q["limit_at"] = time.time()
                        return
                    q["message"] = f"تخطّيت «{item.get('ar', '')}»: ما قدرت حضّر نصّو."
                    continue
                st = self.status(script, item["id"], lang)
                if st["total"] and st["done"] == st["total"]:
                    q["done"] = n
                    continue
                r = await self.generate(script, item["id"], lang)
                if r == "limit":
                    q["message"] = f"وقفت عند الدرس {n} من {len(lessons)}: خلصت الحصة المجانية لليوم. اللي انعمل محفوظ، وبيكمّل لحالو بكرا الصبح."
                    q["limit_at"] = time.time()
                    return
                q["done"] = n
            q["message"] = f"✅ خلص: {len(lessons)} درس صار إلهم صوت نبيل محفوظ."
            q["complete"] = True
        finally:
            q["running"] = False
