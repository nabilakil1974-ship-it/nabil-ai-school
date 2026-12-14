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
    code, d = _try(RuntimeError("429 RESOURCE_EXHAUSTED quota GenerateRequestsPerDayPerProjectPerModel-FreeTier"), monkeypatch)
    assert code == 503 and "حصّته المجانية" in d and "10 الصبح" in d and "Gemini" not in d, d
    code, d = _try(RuntimeError("429 RESOURCE_EXHAUSTED quota GenerateRequestsPerMinutePerProjectPerModel"), monkeypatch)
    assert code == 503 and "دقيقة" in d and "Gemini" not in d, d


def test_busy_message(monkeypatch):
    code, d = _try(RuntimeError("503 UNAVAILABLE overloaded"), monkeypatch)
    assert code == 503 and "جرّب بعد دقيقة" in d and "Gemini" not in d, d


def test_busy_google_is_retried_quietly(monkeypatch):
    import asyncio as aio
    calls = {"n": 0}
    class R:
        text = "{}"; usage_metadata = None
    class M:
        async def generate_content(self, **kw):
            calls["n"] += 1
            if calls["n"] < 3:
                raise RuntimeError("503 UNAVAILABLE: The model is overloaded")
            return R()
    class C:
        def __init__(self, api_key=None):
            self.aio = type("A", (), {"models": M()})()
    monkeypatch.setattr(main.genai, "Client", C)
    async def fast(s): return None
    monkeypatch.setattr(main.asyncio, "sleep", fast)
    out = aio.run(main._gemini_json_only("s", "p"))
    assert calls["n"] == 3 and out[0] == "{}"
