"""A pupil opening a lesson with no saved voice starts its voicing once (then it is saved for everybody)."""
import os, sys, tempfile, asyncio
os.environ["NABIL_ALLOW_SQLITE"] = "1"; os.environ["DATABASE_URL"] = "sqlite:///" + tempfile.mktemp(suffix=".db")
os.environ["GEMINI_API_KEY"] = "free-key"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import importlib, main
importlib.reload(main)
from fastapi.testclient import TestClient


def test_first_open_starts_voicing_once(monkeypatch):
    started = []
    class T:
        def cached(self, lid, lang): return {"title": "x", "sections": []}
    class A:
        jobs = {}
        def get(self, *a): return None
        async def generate(self, script, lid, lang): started.append(lid); return "done"
    monkeypatch.setattr(main, "teacher", lambda: T()); monkeypatch.setattr(main, "laudio", lambda: A())
    async def ok(request): return None
    monkeypatch.setattr(main, "_student_or_admin", ok)
    main._ONDEMAND.clear()
    c = TestClient(main.app)
    assert c.get("/api/lesson-audio/L1/0/0").status_code == 404
    assert c.get("/api/lesson-audio/L1/0/1").status_code == 404
    assert started == ["L1"]
