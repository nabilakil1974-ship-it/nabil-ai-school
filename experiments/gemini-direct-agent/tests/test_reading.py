"""«📖 نص»: reading a photo of a text and correcting a dictation — on the code's own key, charged to its wallet, against a fake model."""
import base64, json
import pytest

import main
from test_student_codes import ADMIN, env, new  # noqa: F401
from test_wallet import w, phone, H, bal  # noqa: F401

IMG = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8" + b"x" * 400).decode()


def fake(monkeypatch, answer, seen):
    async def vision(system, parts):
        seen.append({"system": system, "key": main._EXAM_CODE_KEY.get(), "parts": parts})
        main.ai_meter.record("google/gemini-3.5-flash", on_key=True, tin=900, tout=300)
        return json.dumps(answer, ensure_ascii=False), 900, 300
    monkeypatch.setattr(main, "_gemini_vision", vision)
    monkeypatch.setattr(main, "API_KEY", "fake")


def test_photo_to_text_on_the_codes_key_and_charged(w, monkeypatch):
    c, _, _ = w
    _, s = phone(c)
    seen = []
    fake(monkeypatch, {"ok": True, "lang": "ar", "title": "الاستقلال", "text": "نال لبنان استقلاله سنة ١٩٤٣."}, seen)
    before = bal(c, s)
    r = c.post("/api/reading/read", headers=H(s, ok=True), json={"image_b64": IMG})
    assert r.status_code == 200, r.text
    assert r.json()["text"].startswith("نال لبنان") and r.json()["lang"] == "ar" and r.json()["title"] == "الاستقلال"
    assert seen and seen[0]["key"] and "انسخ النص" in seen[0]["system"] and isinstance(seen[0]["parts"][0], tuple)
    assert bal(c, s)["spent_usd"] > before["spent_usd"]                  # charged after success


def test_unreadable_photo_is_refused_and_not_charged(w, monkeypatch):
    c, _, _ = w
    _, s = phone(c)
    fake(monkeypatch, {"ok": False, "why": "الصورة مش واضحة"}, [])
    before = bal(c, s)
    r = c.post("/api/reading/read", headers=H(s, ok=True), json={"image_b64": IMG})
    assert r.status_code == 422 and "مش واضحة" in r.json()["detail"]
    assert bal(c, s)["platform_usd"] == before["platform_usd"] and bal(c, s)["held_usd"] == 0      # only what the key itself really spent, no price on top


def test_dictation_mistakes_against_the_original(w, monkeypatch):
    c, _, _ = w
    _, s = phone(c)
    seen = []
    fake(monkeypatch, {"written": "ذهبت الى المدرسه", "mistakes": [{"expected": "إلى", "written": "الى", "kind": "همزة", "tip": "إلى تُكتب بهمزة تحت الألف"},
                                                                {"expected": "المدرسة", "written": "المدرسه", "kind": "تاء مربوطة", "tip": "التاء المربوطة بنقطتين"}],
                         "unclear": [], "score": 8, "feedback": "شاطر!"}, seen)
    r = c.post("/api/reading/dictation", headers=H(s, ok=True), json={"image_b64": IMG, "original": "ذهبتُ إلى المدرسة."})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["score"] == 8 and [m["expected"] for m in j["mistakes"]] == ["إلى", "المدرسة"] and j["feedback"] == "شاطر!"
    assert "ذهبتُ إلى المدرسة." in seen[0]["parts"][1]
    assert c.post("/api/reading/dictation", headers=H(s, ok=True), json={"image_b64": IMG, "original": " "}).status_code == 400
