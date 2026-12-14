"""«وضع الحصة»: the paid class key is used only while the teacher has switched the class on with his PIN."""
import os, sys, tempfile
os.environ["NABIL_ALLOW_SQLITE"] = "1"; os.environ["DATABASE_URL"] = "sqlite:///" + tempfile.mktemp(suffix=".db")
os.environ["GEMINI_API_KEY"] = "free-key"; os.environ["GEMINI_CLASS_KEY"] = "class-key"; os.environ["NABIL_CLASS_PIN"] = "4321"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import importlib, main
importlib.reload(main)
from fastapi.testclient import TestClient


def test_class_mode():
    c = TestClient(main.app)
    assert main.gkey() == "free-key"
    assert c.get("/api/class-mode").json()["on"] is False
    assert c.post("/api/class-mode", json={"pin": "0000", "on": True}).status_code == 403
    assert main.gkey() == "free-key"
    d = c.post("/api/class-mode", json={"pin": "4321", "on": True, "minutes": 60}).json()
    assert d["on"] and d["minutes_left"] == 60 and main.gkey() == "class-key"
    main._CLASS["until"] = 1                      # the hour is over → back to the free key by itself
    assert main.gkey() == "free-key" and c.get("/api/class-mode").json()["on"] is False
    c.post("/api/class-mode", json={"pin": "4321", "on": True}); c.post("/api/class-mode", json={"pin": "4321", "on": False})
    assert main.gkey() == "free-key"
    assert c.get("/class").status_code == 200 and "وضع الحصة" in c.get("/class").text


def test_no_class_key_means_never_paid():
    main.CLASS_KEY = ""
    main._CLASS["until"] = 9e12
    assert main.gkey() == "free-key"
    main.CLASS_KEY = "class-key"; main._CLASS["until"] = 0


def test_class_voice_through_openrouter(monkeypatch):
    import asyncio, lesson_audio
    calls = []
    async def fake_or(key, text):
        calls.append(("or", key)); return b"\x00\x00" * 24000
    async def fake_g(key, text):
        calls.append(("g", key)); return b"\x00\x00" * 24000
    monkeypatch.setattr(lesson_audio, "openrouter_pcm", fake_or); monkeypatch.setattr(lesson_audio, "gemini_pcm", fake_g)
    monkeypatch.setattr(main, "CLASS_KEY", ""); monkeypatch.setattr(main, "CLASS_OR_KEY", "sk-or-test")
    main._GEM_CACHE.clear(); main._CLASS["until"] = 0
    c = TestClient(main.app)
    c.get("/api/tts", params={"t": "مرحبا يا شباب", "v": "gemini"})
    assert calls and calls[-1] == ("g", "free-key")           # no class: the free key
    assert c.post("/api/class-mode", json={"pin": "4321", "on": True}).json()["on"]
    main._GEM_CACHE.clear()
    r = c.get("/api/tts", params={"t": "هلّق الحصة شغّالة", "v": "gemini"})
    assert r.status_code == 200 and calls[-1] == ("or", "sk-or-test")   # class: the OpenRouter credit
    assert main.gkey() == "free-key"                          # the written answers stay on the free key
    main._CLASS["until"] = 0


def test_pin_with_arabic_digits_and_spaces():
    c = TestClient(main.app)
    assert c.post("/api/class-mode", json={"pin": " ٤٣٢١ ", "on": True}).json()["on"]
    c.post("/api/class-mode", json={"pin": "4321", "on": False})
