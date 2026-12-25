"""«📁 شغلك جاهز»: kinds, file checks, ×3 / ×4 prices, and a whole job against a fake OpenRouter (no money, no network)."""
import asyncio, base64, io, time, uuid
import pytest

import jobs, wallet, powerpoint as pp
from test_wallet import w, phone, H, bal  # noqa: F401
from test_student_codes import env  # noqa: F401


@pytest.fixture(autouse=True)
def at_once(monkeypatch):
    async def now(jid, work):
        await work
    monkeypatch.setattr(jobs, "_spawn", now)


def test_kinds():
    assert jobs.kind_of("لوّنلي هالصورة القديمة", "image/jpeg") == "photo"
    assert jobs.kind_of("", "image/png") == "photo"
    assert jobs.kind_of("حوّل هالصورة لجدول Excel", "image/png") == "file"
    assert jobs.kind_of("اكتبلي الإطار النظري لرسالة ماجستير عن التنمر", "") == "heavy"
    assert jobs.kind_of("اعمللي Google Form استبيان عن التعليم عن بعد", "") == "heavy"
    assert jobs.kind_of("رتّبلي هالجدول بإكسل", "application/pdf") == "file"


def _docx(words=80):
    import docx
    d = docx.Document(); d.add_paragraph(" ".join(["كلمة"] * words))
    b = io.BytesIO(); d.save(b); return b.getvalue()


def test_check():
    assert jobs.check(_docx(), "a.docx") == ""
    assert "كلمة" in jobs.check(_docx(5), "a.docx")
    assert jobs.check(b"x" * 500, "a.xlsx") == "الملف مش ملف Office صالح"
    assert jobs.check(b"tiny", "a.pdf") == "الملف فاضي تقريباً"


def test_multipliers(w):
    cfg = wallet.config()
    assert wallet._mult(cfg["prices"]["job_file"], cfg["rates"]) == 3.0
    assert wallet._mult(cfg["prices"]["job_heavy"], cfg["rates"]) == 4.0
    assert wallet._mult(cfg["prices"]["job_photo"], cfg["rates"]) == 4.0
    assert wallet._mult(cfg["prices"]["lesson_prep"], cfg["rates"]) == 2.0      # the rest of the platform keeps ×2


def test_photo_job_charged_four_times_the_cost(w, monkeypatch):
    c, _, _ = w
    _, s = phone(c, amount=5.0)
    img = io.BytesIO()
    from PIL import Image
    Image.new("RGB", (40, 30), (90, 90, 90)).save(img, "PNG")

    async def chat(key, body, timeout):
        assert body["model"] == jobs.IMAGE_MODEL and key.startswith("sk-")
        return {"usage": {"cost": 0.05}, "choices": [{"message": {"images": [{"image_url": {"url": "data:image/png;base64," + base64.b64encode(img.getvalue()).decode()}}]}}]}
    monkeypatch.setattr(pp, "_chat", chat)
    r = c.post("/api/student/code/jobs", headers=H(s, ok=True), json={"request": "لوّنلي هالصورة", "file_name": "old.png", "file_mime": "image/png",
                                                                        "file_b64": base64.b64encode(img.getvalue()).decode()})
    assert r.status_code == 200 and r.json()["kind"] == "photo"
    jid = r.json()["job_id"]
    for _ in range(50):
        st = c.get(f"/api/student/code/jobs/{jid}", headers={"x-nabil-code-session": s}).json()
        if st["status"] in ("completed", "failed"):
            break
        time.sleep(0.1)
    assert st["status"] == "completed", st
    d = c.get(f"/api/student/code/jobs/{jid}/download", headers={"x-nabil-code-session": s})
    assert d.status_code == 200 and d.content[:2] == b"\xff\xd8"
    b = bal(c, s)
    assert b["spent_usd"] == pytest.approx(0.20, rel=0.02)          # 4 × 0.05


def _wait(c, s, jid):
    for _ in range(400):
        st = c.get(f"/api/student/code/jobs/{jid}", headers={"x-nabil-code-session": s}).json()
        if st["status"] in ("completed", "failed"):
            return st
        time.sleep(0.1)
    return st


@pytest.mark.parametrize("text,service_mult,cited", [("اعمللي ملف PDF مرتب عن الكسور", 3, False), ("اعمللي PDF بالإطار النظري لرسالة ماجستير عن التنمر المدرسي", 4, True)])
def test_file_and_research_jobs(w, monkeypatch, text, service_mult, cited):
    c, _, _ = w
    _, s = phone(c, amount=10.0)
    seen = {}

    async def ask(jid, key, body, a):
        seen["order"] = body["input"][0]["content"][0]["text"]
        a.calls, a.containers, a.text = 3, ["cntr_1"], '{"ok":true}'

    async def cost(key, a, model):
        import ai_meter
        ai_meter.record(model, {}, on_key=True, usd=0.10)

    async def fetch(key, containers):
        assert containers == ["cntr_1"]
        return _docx(), "NABIL_result.docx"

    async def sources(key, t):
        return [{"cite": "Olweus, D. (1993). Bullying at school. Blackwell.", "url": "https://example.org/olweus"}]
    monkeypatch.setattr(pp, "_ask", ask); monkeypatch.setattr(pp, "_record_cost", cost)
    monkeypatch.setattr(jobs, "_fetch", fetch); monkeypatch.setattr(jobs, "_sources", sources)
    r = c.post("/api/student/code/jobs", headers=H(s, ok=True), json={"request": text})
    assert r.status_code == 200, r.text
    st = _wait(c, s, r.json()["job_id"])
    assert st["status"] == "completed" and st["file"] == "NABIL_result.docx", st
    assert ("Olweus" in seen["order"]) == cited                       # research cites only the real sources found
    assert bal(c, s)["spent_usd"] == pytest.approx(0.10 * service_mult, rel=0.02)


@pytest.mark.parametrize("text,mult,cited", [("اعمللي جدول اكسل لعلامات 3 تلاميذ مع المعدل", 3, False), ("اكتبلي الإطار النظري لرسالة ماجستير عن التنمر المدرسي", 4, True)])
def test_fast_road_in_seconds(w, monkeypatch, text, mult, cited):
    """Word and Excel: one OpenRouter answer, the file drawn here; the shell is never asked."""
    c, _, _ = w
    _, s = phone(c, amount=10.0)
    seen = {}

    async def chat(key, body, timeout):
        seen["prompt"] = body["messages"][1]["content"]
        spec = ({"kind": "xlsx", "file": "علامات", "sheets": [{"name": "علامات", "rows": [["التلميذ", "رياضيات", "علوم", "المعدل"], ["تلميذ 1", 15, 12, "=AVERAGE(B2:C2)"]]}]}
                if mult == 3 else {"kind": "docx", "file": "اطار", "blocks": [{"t": "h1", "x": "الإطار النظري"}, {"t": "p", "x": "نص " * 60}]})
        import json as J
        return {"usage": {"cost": 0.01}, "choices": [{"message": {"content": J.dumps(spec, ensure_ascii=False)}}]}

    async def never(*a, **k):
        raise AssertionError("the shell is not needed for Word / Excel")

    async def sources(key, t):
        return [{"cite": "Olweus, D. (1993). Bullying at school. Blackwell.", "url": "https://example.org/olweus"}]
    monkeypatch.setattr(pp, "_chat", chat); monkeypatch.setattr(pp, "_ask", never); monkeypatch.setattr(jobs, "_sources", sources)
    r = c.post("/api/student/code/jobs", headers=H(s, ok=True), json={"request": text})
    st = _wait(c, s, r.json()["job_id"])
    assert st["status"] == "completed" and st["file"].endswith(".xlsx" if mult == 3 else ".docx"), st
    assert ("Olweus" in seen["prompt"]) == cited
    assert bal(c, s)["spent_usd"] == pytest.approx(0.01 * mult, rel=0.02)


def test_photo_studio_merges_two_photos(w, monkeypatch):
    c, _, _ = w
    _, s = phone(c, amount=5.0)
    img = io.BytesIO()
    from PIL import Image
    Image.new("RGB", (30, 30), (200, 10, 10)).save(img, "PNG")
    b64 = base64.b64encode(img.getvalue()).decode()
    seen = {}

    async def chat(key, body, timeout):
        content = body["messages"][0]["content"]
        seen["images"] = sum(1 for p in content if p["type"] == "image_url"); seen["ask"] = content[0]["text"]
        return {"usage": {"cost": 0.05}, "choices": [{"message": {"images": [{"image_url": {"url": "data:image/png;base64," + b64}}]}}]}
    monkeypatch.setattr(pp, "_chat", chat)
    r = c.post("/api/student/code/jobs", headers=H(s, ok=True), json={"request": "ادمج الصورتين بصورة وحدة", "mode": "photo", "file_name": "a.png", "file_mime": "image/png",
                                                                        "file_b64": b64, "file2_mime": "image/png", "file2_b64": b64})
    assert r.status_code == 200 and r.json()["kind"] == "photo"
    st = _wait(c, s, r.json()["job_id"])
    assert st["status"] == "completed" and seen["images"] == 2 and "Edit the attached photo" in seen["ask"]
    assert bal(c, s)["spent_usd"] == pytest.approx(0.20, rel=0.02)
