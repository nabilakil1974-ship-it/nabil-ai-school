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
    assert d["on"] and d["minutes_left"] == 60 and len(d["ct"]) == 32 and main.gkey() == "free-key"   # answers stay free
    assert "ct" not in c.get("/api/class-mode").json()                  # the device token is never shown to others
    main._CLASS["until"] = 1                      # the hour is over → back to the free key by itself
    assert main.gkey() == "free-key" and c.get("/api/class-mode").json()["on"] is False
    c.post("/api/class-mode", json={"pin": "4321", "on": True}); c.post("/api/class-mode", json={"pin": "4321", "on": False})
    assert main.gkey() == "free-key" and main._CLASS["token"] == ""
    assert c.get("/class").status_code == 200 and "وضع الحصة" in c.get("/class").text


def test_no_class_key_means_never_paid():
    main.CLASS_KEY = ""
    main._CLASS["until"] = 9e12
    assert main.gkey() == "free-key"
    main.CLASS_KEY = "class-key"; main._CLASS["until"] = 0


def test_class_voice_through_openrouter(monkeypatch):
    import lesson_audio
    calls = []
    async def fake_or(key, text, info=None):
        calls.append(("or", key)); return b"\x00\x00" * 24000
    async def fake_g(key, text):
        calls.append(("g", key)); return b"\x00\x00" * 24000
    monkeypatch.setattr(lesson_audio, "openrouter_pcm", fake_or); monkeypatch.setattr(lesson_audio, "gemini_pcm", fake_g)
    monkeypatch.setattr(main, "CLASS_KEY", ""); monkeypatch.setattr(main, "CLASS_OR_KEY", "sk-or-test")
    main._GEM_CACHE.clear(); main._CLASS["until"] = 0
    c = TestClient(main.app)
    assert c.post("/api/class-mode/try", json={"pin": "0000"}).status_code == 403 and not calls
    r = c.post("/api/class-mode/try", json={"pin": "4321"})
    assert r.status_code == 200 and r.headers["content-type"] == "audio/mpeg" and calls[-1] == ("or", "sk-or-test")
    assert main.gkey() == "free-key"                          # the written answers stay on the free key
    main._CLASS["until"] = 0; main._GEM_CACHE.clear()
    import asyncio
    asyncio.run(main._gemini_voice("بلا حصة"))
    assert calls[-1] == ("g", "free-key")                     # no class: the free key


def test_pin_with_arabic_digits_and_spaces():
    c = TestClient(main.app)
    assert c.post("/api/class-mode", json={"pin": " ٤٣٢١ ", "on": True}).json()["on"]
    c.post("/api/class-mode", json={"pin": "4321", "on": False})


def test_class_answer_cap(monkeypatch):
    c = TestClient(main.app)
    monkeypatch.setattr(main, "CLASS_MAX_ANSWERS", 2)
    c.post("/api/class-mode", json={"pin": "4321", "on": True})
    assert main.class_on()
    main._CLASS["used"] = 2
    assert not main.class_on()                                       # the allowance is used up → free again
    d = c.get("/api/class-mode").json(); assert d["on"] is False
    c.post("/api/class-mode", json={"pin": "4321", "on": True})       # a new class: a fresh allowance
    assert main.class_on() and main._CLASS["used"] == 0
    c.post("/api/class-mode", json={"pin": "4321", "on": False})


def test_only_the_teachers_device_gets_the_paid_voice(monkeypatch):
    import asyncio, lesson_audio
    calls = []
    async def fake_or(key, text, info=None):
        calls.append("paid"); return b"\x00\x00" * 2400
    async def fake_g(key, text):
        calls.append("free"); return b"\x00\x00" * 2400
    monkeypatch.setattr(lesson_audio, "openrouter_pcm", fake_or); monkeypatch.setattr(lesson_audio, "gemini_pcm", fake_g)
    monkeypatch.setattr(main, "CLASS_OR_KEY", "sk-or-test")
    async def ok(request):
        return None
    monkeypatch.setattr(main, "_student_or_admin", ok)
    c = TestClient(main.app)
    ct = c.post("/api/class-mode", json={"pin": "4321", "on": True}).json()["ct"]
    main._GEM_CACHE.clear()
    c.get("/api/tts", params={"t": "طالب بلا بطاقة", "v": "gemini"})
    c.get("/api/tts", params={"t": "طالب ببطاقة غلط", "v": "gemini", "ct": "0" * 32})
    c.get("/api/tts", params={"t": "جهاز الأستاذ", "v": "gemini", "ct": ct})
    assert calls == ["free", "free", "paid"], calls
    c.post("/api/class-mode", json={"pin": "4321", "on": False})
    main._GEM_CACHE.clear()
    c.get("/api/tts", params={"t": "بعد الحصة", "v": "gemini", "ct": ct})
    assert calls[-1] == "free"


def test_class_device_by_header():
    c = TestClient(main.app)
    ct = c.post("/api/class-mode", json={"pin": "4321", "on": True}).json()["ct"]
    class R:
        def __init__(self, h): self.headers = h; self.query_params = {}
    assert main.class_device(R({"x-nabil-class": ct}))
    assert not main.class_device(R({"x-nabil-class": "f" * 32})) and not main.class_device(R({}))
    c.post("/api/class-mode", json={"pin": "4321", "on": False})
    assert not main.class_device(R({"x-nabil-class": ct}))


def test_class_device_answers_through_openrouter(monkeypatch):
    got = []
    async def fake_answer(system, msgs):
        got.append(msgs[-1]["content"][:20]); return "جواب الحصة"
    monkeypatch.setattr(main, "openrouter_answer", fake_answer); monkeypatch.setattr(main, "CLASS_OR_KEY", "sk-or-test")
    c = TestClient(main.app)
    ct = c.post("/api/class-mode", json={"pin": "4321", "on": True}).json()["ct"]
    r = c.post("/api/chat/stream", json={"message": "شو يعني كسر؟"}, headers={"X-Nabil-Class": ct})
    assert r.status_code == 200 and "جواب الحصة" in r.text and got
    c.post("/api/class-mode", json={"pin": "4321", "on": False})
