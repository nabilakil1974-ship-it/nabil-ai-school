"""When Gemini fails while an exam is being made, the teacher reads why (Arabic), never a bare «صار خطأ»."""
import os, sys, tempfile
os.environ["NABIL_ALLOW_SQLITE"] = "1"; os.environ["DATABASE_URL"] = "sqlite:///" + tempfile.mktemp(suffix=".db")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import main
from fastapi.testclient import TestClient


def _try(exc, monkeypatch):
    async def boom(s, p):
        raise exc
    monkeypatch.setattr(main, "_gemini_json", boom); monkeypatch.setattr(main, "API_KEY", "k")
    main._exams = None
    c = TestClient(main.app)
    r = c.post("/api/exams", json={"grade": 7, "subject": "math", "lesson_ids": [], "custom_lessons": "المعادلات", "duration": 60,
                                   "difficulty": "medium", "language": "ar"}, headers={"X-Nabil-Teacher": "a" * 32})
    return r.status_code, r.json().get("detail", "")


def test_quota_message(monkeypatch):
    code, d = _try(RuntimeError("429 RESOURCE_EXHAUSTED quota"), monkeypatch)
    assert code == 503 and "حصة Gemini" in d, d


def test_busy_message(monkeypatch):
    code, d = _try(RuntimeError("503 UNAVAILABLE overloaded"), monkeypatch)
    assert code == 503 and "مشغول" in d, d
