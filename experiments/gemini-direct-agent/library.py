"""The NABIL platform library as Nabil's source of knowledge.

The catalogue (data/library-catalog.json) lists the platform's lessons: full lessons in public/lessons/discover
(maths) and the science lessons of catalog-sciences.json (text from /api/lesson-cache). For one lesson, the source
text is taken, in order, from: the discover lesson JSON, the pre-generated lesson cache, the pupil's school book
(/api/voice/book). If none has text, the lesson is marked "title only" and Nabil says so: he then teaches from the
Lebanese curriculum title without claiming it comes from the platform.
Read-only HTTPS calls to the existing tutor service; nothing in that service is changed.
"""
from __future__ import annotations

import json
import os
import re
from functools import lru_cache
from typing import Any, Dict, List, Optional

import httpx

ROOT = os.path.dirname(__file__)
NABIL_BASE = os.getenv("NABIL_API_URL", "https://nabil-ai-tutor-preview.onrender.com").rstrip("/")
MAX_SOURCE_CHARS = 14000


@lru_cache(maxsize=1)
def catalog() -> List[Dict[str, Any]]:
    with open(os.path.join(ROOT, "data", "library-catalog.json"), encoding="utf-8") as f:
        return json.load(f)["lessons"]


def lessons(grade: int = 0, subject: str = "") -> List[Dict[str, Any]]:
    return [x for x in catalog() if (not grade or x["grade"] == grade) and (not subject or x["subject"] == subject)]


def lesson(lesson_id: str) -> Optional[Dict[str, Any]]:
    return next((x for x in catalog() if x["id"] == lesson_id), None)


def _texts(value) -> List[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        out: List[str] = []
        for v in value:
            out += _texts(v)
        return out
    if isinstance(value, dict):
        out = []
        for v in value.values():
            out += _texts(v)
        return out
    return []


def discover_text(d: Dict[str, Any]) -> str:
    """Readable source text of a discover lesson: goals, every teaching step (Arabic + English line), questions with answers."""
    out = ["Lesson: " + (d.get("ar") or "") + " / " + " / ".join(d.get("title") or [])]
    if d.get("goals"):
        out.append("Goals: " + " | ".join(d["goals"]))
    for st in d.get("steps") or []:
        t = st.get("t") or []
        out.append("\n## " + (t[0] if t else ""))
        for line in st.get("lines") or []:
            if isinstance(line, list) and line:
                out.append("- " + line[0] + ((" / " + line[1]) if len(line) > 1 and line[1] != line[0] else ""))
    for q in (d.get("pre") or []) + (d.get("post") or []):
        qt = q.get("q") or []
        ans = q.get("n") if q.get("n") is not None else (q.get("o")[q["a"]][0] if q.get("o") and isinstance(q.get("a"), int) else "")
        out.append("Question: " + (qt[0] if qt else q.get("ar", "")) + " — answer: " + str(ans))
    return "\n".join(out)[:MAX_SOURCE_CHARS]


async def _get_json(url: str, params: Optional[dict] = None, timeout: float = 20) -> Optional[dict]:
    try:
        async with httpx.AsyncClient(timeout=timeout) as http:
            r = await http.get(url, params=params)
            return r.json() if r.status_code == 200 else None
    except Exception:
        return None


async def source(lesson_id: str) -> Dict[str, Any]:
    """{lesson, kind: discover|cache|book|title, text, figs} — figs are the lesson's own SVG figures (discover)."""
    item = lesson(lesson_id)
    if not item:
        return {"lesson": None, "kind": "missing", "text": "", "figs": {}}
    if item["source"] == "file":                        # a lesson kept as a file in data/lessons (e.g. chapter 8 functional groups)
        try:
            with open(os.path.join(ROOT, "data", "lessons", lesson_id + ".md"), encoding="utf-8") as f:
                return {"lesson": item, "kind": "file", "text": f.read()[:MAX_SOURCE_CHARS], "figs": {}}
        except OSError:
            pass
    if item["source"] == "discover":
        d = await _get_json(f"{NABIL_BASE}/lessons/discover/{lesson_id}.json")
        if d:
            return {"lesson": item, "kind": "discover", "text": discover_text(d), "figs": d.get("figs") or {}}
    c = await _get_json(f"{NABIL_BASE}/api/lesson-cache", {"id": lesson_id})
    if c and c.get("hit") and len(str(c.get("answer") or "")) > 300:
        return {"lesson": item, "kind": "cache", "text": str(c["answer"])[:MAX_SOURCE_CHARS], "figs": {}}
    if item["subject"] in ("chemistry", "physics", "biology") and item.get("en"):
        b = None
        try:
            async with httpx.AsyncClient(timeout=150) as http:
                r = await http.post(f"{NABIL_BASE}/api/voice/book", json={"subject": item["subject"], "grade": item["grade"],
                                                                         "lesson": item["en"], "lang": "en", "branch": item.get("track", "")})
                b = r.json()
        except Exception:
            b = None
        if b and b.get("ok") and len(str(b.get("text") or "")) > 300:
            return {"lesson": item, "kind": "book", "text": str(b["text"])[:MAX_SOURCE_CHARS], "figs": {}}
    return {"lesson": item, "kind": "title", "text": "", "figs": {}}
