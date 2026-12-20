"""NABIL platform tools for the single NABIL AI assistant (moved here from the LiveKit agent).

Each tool is a plain HTTPS call to the existing free endpoints of the tutor service
(NABIL_API_URL, default https://nabil-ai-tutor-preview.onrender.com):
  ask_nabil_brain     -> /api/voice/ask      regulations 1130/1845/112, school administration, people, lessons
  ask_nabil_platform  -> /api/ask            curriculum lessons, exercises, model exams, solved sessions
  open_nabil_library  -> /api/voice/library  a precise model exam / official session / lesson question
  open_school_book    -> /api/voice/book     the pupil's school textbook: page, exercise, lesson
and screen_context  -> /api/voice/screen     what the pupil sees on the platform page (board, lesson, exam).
No LiveKit, no paid service.
"""
from __future__ import annotations

import os
from typing import Any, Dict

import contextvars

import httpx

NABIL_BASE = os.getenv("NABIL_API_URL", "https://nabil-ai-tutor-preview.onrender.com").rstrip("/")

# Gemini function declarations (JSON schema). Descriptions keep the LiveKit agent's rules.
DECLARATIONS = [
    {
        "name": "ask_nabil_brain",
        "description": (
            "Regulations of Lebanese public schools (decision 1130), school funds (1845), staff law (112), duties of the "
            "director, teachers and pupils, attendance and absences, salaries and compensations, exam rules, the NABIL "
            "platform, people (the real Ustaz Nabil Akil, Sonia Akil, any teacher or director) and lesson explanations. "
            "Call it before answering any question about a person, a school rule or the platform; answer from its reply."
        ),
        "parameters": {"type": "object", "properties": {"question": {"type": "string"}}, "required": ["question"]},
    },
    {
        "name": "ask_nabil_platform",
        "description": "Lebanese curriculum lessons, exercises, model exams and solved official sessions of the NABIL platform.",
        "parameters": {"type": "object", "properties": {
            "question": {"type": "string"},
            "grade": {"type": "integer", "description": "school grade 1-12, 0 if unknown"}}, "required": ["question"]},
    },
    {
        "name": "open_nabil_library",
        "description": (
            "Open and read a precise document of the platform: a model exam or a solved official session (kind='exam': "
            "subject, grade 9 or 12, branch LS/GS/SE/LH, model number, or official year and session), or a lesson with its "
            "numbered questions and solutions (kind='lesson': grade, title, question number). 'دورة 2017 رقم 1' means "
            "kind='exam', year=2017, session=1 ('استثنائية' or 'رقم 2' = session 2). Call it immediately, even if subject "
            "or branch is missing: it returns the options to ask about. Then solve the requested question yourself step by step."
        ),
        "parameters": {"type": "object", "properties": {
            "kind": {"type": "string", "enum": ["exam", "lesson"]},
            "subject": {"type": "string"}, "grade": {"type": "integer"}, "branch": {"type": "string"},
            "model": {"type": "integer"}, "year": {"type": "integer"}, "session": {"type": "integer"},
            "title": {"type": "string"}, "number": {"type": "integer"}}, "required": ["kind"]},
    },
    {
        "name": "open_school_book",
        "description": (
            "Open the pupil's official Lebanese school textbook (every subject, grades 1-12, English, French and Arabic "
            "editions) and read a printed page, an exercise on it, or the start of a lesson. Use it whenever the pupil "
            "mentions his book ('تمرين 3 صفحة 45 بكتاب الفيزياء'). If it answers with a question (grade, English or French "
            "book, branch), ask the pupil and call it again; if it says it is still reading, call it again with the same "
            "arguments. With the page text, solve or explain the exercise yourself and say it is from his book, page N."
        ),
        "parameters": {"type": "object", "properties": {
            "subject": {"type": "string"}, "grade": {"type": "integer"}, "page": {"type": "integer"},
            "exercise": {"type": "integer"}, "lesson": {"type": "string"},
            "language": {"type": "string", "description": "en, fr or ar: the language of the pupil's book"},
            "branch": {"type": "string"}, "guide": {"type": "boolean"}}, "required": ["subject"]},
    },
]

TOOL_STATUS = {
    "ask_nabil_brain": "لحظة، عم دوّر بمعلومات المنصة…",
    "ask_nabil_platform": "لحظة، عم دوّر بدروس المنصة…",
    "open_nabil_library": "لحظة، عم افتح الدورة أو الدرس…",
    "open_school_book": "لحظة، عم افتح كتابك…",
}


SESSION: "contextvars.ContextVar[str]" = contextvars.ContextVar("nabil_code_session", default="")


async def _post(path: str, payload: Dict[str, Any], timeout: float) -> Dict[str, Any]:
    code = SESSION.get()                                        # the student's code goes along: the platform answers on his own key
    async with httpx.AsyncClient(timeout=timeout) as http:
        response = await http.post(NABIL_BASE + path, json=payload, headers={"x-nabil-code-session": code} if code else {})
        return response.json()


async def ask_nabil_brain(args: Dict[str, Any], session: str) -> str:
    try:
        data = await _post("/api/voice/ask", {"q": str(args.get("question", ""))[:1500], "session": session}, 60)
    except Exception:
        return "تعذّر الوصول إلى عقل منصة نبيل الآن. اعتذر واقترح المحاولة بعد قليل."
    if not data.get("ok"):
        return "لم يجد عقل المنصة جواباً موثقاً. جرّب أداة التمارين إذا كان السؤال عن تمرين."
    return str(data.get("answer", ""))[:3500]


async def ask_nabil_platform(args: Dict[str, Any], session: str) -> str:
    payload = {"q": str(args.get("question", ""))[:1200], "grade": int(args.get("grade") or 0), "voice": True}
    try:
        data = await _post("/api/ask", payload, 60)
    except Exception:
        return "تعذّر الوصول إلى منصة نبيل الآن. جرّب open_nabil_library للدروس والامتحانات."
    if not data.get("ok"):
        return "لم تُرجع المنصة جواباً (" + str(data.get("error", ""))[:120] + "). جرّب open_nabil_library."
    sources = ", ".join(i.get("title", "") for i in (data.get("sources") or [])[:2] if i.get("title"))
    return str(data.get("answer", ""))[:3000] + (("\nالمصدر: " + sources) if sources else "")


async def open_nabil_library(args: Dict[str, Any], session: str) -> str:
    keys = ("kind", "subject", "grade", "branch", "model", "year", "session", "title", "number")
    payload = {k: args.get(k, 0 if k in ("grade", "model", "year", "session", "number") else "") for k in keys}
    try:
        data = await _post("/api/voice/library", payload, 120)
    except Exception as exc:
        return "تعذّر فتح مكتبة المنصة الآن (" + type(exc).__name__ + ")."
    if not data.get("ok"):
        if data.get("options"):
            return (data.get("note") or "في أكثر من دورة، اسأل التلميذ أي وحدة:") + "\n" + "\n".join(map(str, data["options"][:20]))
        if data.get("note"):
            return str(data["note"])
        return "ما لقيت هالمستند. المتوفر: " + ", ".join(map(str, (data.get("available") or [])[:40]))
    head = str(data.get("title") or data.get("id") or "") + "\n" + (str(data["note"]) + "\n" if data.get("note") else "")
    if data.get("question"):
        return head + "السؤال المطلوب: " + str(data["question"]) + "\n\n" + str(data.get("text", ""))[:4000]
    return head + str(data.get("text", ""))[:8000]


async def open_school_book(args: Dict[str, Any], session: str) -> str:
    payload = {"subject": args.get("subject", ""), "grade": int(args.get("grade") or 0), "page": int(args.get("page") or 0),
               "exercise": int(args.get("exercise") or 0), "lesson": args.get("lesson", ""), "lang": args.get("language", ""),
               "branch": args.get("branch", ""), "guide": bool(args.get("guide", False))}
    try:
        data = await _post("/api/voice/book", payload, 150)
    except Exception as exc:
        return "تعذّر فتح مكتبة الكتب الآن (" + type(exc).__name__ + "). اطلب من التلميذ يقرألك التمرين."
    if not data.get("ok"):
        options = "\n".join(map(str, (data.get("options") or [])[:20]))
        return str(data.get("note") or "ما قدرت افتح الكتاب.") + ("\n" + options if options else "")
    if data.get("books"):
        return str(data.get("note") or "") + "\n" + "\n".join(map(str, data["books"][:20]))
    return str(data.get("title") or "") + "\n" + str(data.get("note") or "") + "\n\n" + str(data.get("text", ""))[:8000]


TOOLS = {f.__name__: f for f in (ask_nabil_brain, ask_nabil_platform, open_nabil_library, open_school_book)}


async def run_tool(name: str, args: Dict[str, Any], session: str) -> str:
    fn = TOOLS.get(name)
    if not fn:
        return "أداة غير معروفة."
    return await fn(dict(args or {}), session)


async def screen_context(room: str) -> str:
    """What the pupil sees now on the platform page (posted by the page for this room)."""
    if not room:
        return ""
    try:
        async with httpx.AsyncClient(timeout=3) as http:
            data = (await http.get(NABIL_BASE + "/api/voice/screen", params={"room": room})).json()
    except Exception:
        return ""
    if not data.get("ok"):
        return ""
    return (str(data.get("title", "")) + " — " + str(data.get("text", "")))[:3800]
