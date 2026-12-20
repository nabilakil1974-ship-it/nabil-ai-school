"""PowerPoint lessons against a fake OpenRouter: the price first, paid only for a stored and checked file, nothing for a failure."""
import io, json, time, uuid
import pytest
from pptx import Presentation

import powerpoint, pptx_deck, wallet
from test_student_codes import ADMIN, env, new  # noqa: F401
from test_wallet import H, bal, phone, w  # noqa: F401

LESSON = {"title": "قانون أوم", "subject": "فيزياء", "grade": "التاسع", "language": "ar", "pictures": False}


def deck(**k):
    q = {"type": "quiz", "title": "سؤال", "text": "ما وحدة المقاومة؟", "options": ["الأوم", "الفولت", "الأمبير"], "answer": 0, "why": "لأن R = U / I", "notes": "n"}
    c = {"type": "concept", "title": "الفكرة", "text": "التوتر يساوي المقاومة ضرب الشدة: $U = R \\times I$", "items": ["U بالفولت", "I بالأمبير"], "notes": "اشرح", "image": "a simple electric circuit"}
    e = {"type": "example", "title": "مثال", "problem": "R = 20 Ω و U = 12 V. احسب I.", "steps": ["I = U / R", "I = 12 / 20"], "answer": "0.6 A", "notes": "n"}
    t = {"type": "table", "title": "جدول", "columns": ["U", "I"], "rows": [["2", "0.2"], ["4", "0.4"]], "notes": "n"}
    return {"title": "قانون أوم", "subtitle": "s", "objectives": ["يكتب القانون", "يحسب المقاومة"], "summary": ["U = R × I", "R ثابتة"], "exit_question": "ما هي R؟", "slides": [c, q, e, t, c, q, e, q], **k}


@pytest.fixture
def p(w, monkeypatch):
    say = {"text": [json.dumps(deck(), ensure_ascii=False)], "cost": 0.08, "calls": []}

    async def chat(key, body, timeout):
        say["calls"].append((key, body["model"]))
        if "modalities" in body:
            from PIL import Image
            import base64
            b = io.BytesIO(); Image.new("RGB", (300, 300), (9, 99, 200)).save(b, "PNG")
            return {"choices": [{"message": {"images": [{"image_url": {"url": "data:image/png;base64," + base64.b64encode(b.getvalue()).decode()}}]}}], "usage": {"cost": 0.034}}
        t = say["text"].pop(0) if len(say["text"]) > 1 else say["text"][0]
        if isinstance(t, Exception):
            raise t
        return {"choices": [{"message": {"content": t}}], "usage": {"prompt_tokens": 2000, "completion_tokens": 8000, "cost": say["cost"]}}
    monkeypatch.setattr(powerpoint, "_chat", chat)
    with w[0] as c:                                                    # one server loop for the whole test, as in real life
        yield c, say


def make(c, s, **k):
    op, body = uuid.uuid4().hex, {**LESSON, **k}
    r = c.post("/api/student/code/powerpoint/generate", json=body, headers=H(s, op))
    assert r.status_code == 409, r.text
    text = r.json()["detail"]["quote"]["text"]
    r = c.post("/api/student/code/powerpoint/generate", json=body, headers=H(s, op, ok=True))
    assert r.status_code == 200, r.text
    again = c.post("/api/student/code/powerpoint/generate", json=body, headers=H(s, op, ok=True)).json()
    assert again["job_id"] == r.json()["job_id"]                        # pressed twice: one lesson, one price
    for _ in range(200):
        j = c.get(f"/api/student/code/powerpoint/jobs/{r.json()['job_id']}", headers=H(s)).json()
        if j["status"] in ("completed", "failed"):
            return text, j
        time.sleep(0.1)
    raise AssertionError(j)


def test_file_arrives_then_twice_the_cost_is_taken(p):
    c, say = p
    _, s = phone(c, "PREMIUM", 5.0)
    text, j = make(c, s)
    assert "0.18$" in text and "0.27$" in text
    assert j["status"] == "completed" and j["charged_usd"] == pytest.approx(0.16)
    f = c.get(f"/api/student/code/powerpoint/jobs/{j['job_id']}/download", headers=H(s))
    d = Presentation(io.BytesIO(f.content))
    assert len(d.slides) == j["slides"] >= 12
    for sl in d.slides:
        assert "NABIL AI" in [x.text_frame.text for x in sl.shapes if x.has_text_frame]
    every = " ".join(x.text_frame.text for sl in d.slides for x in sl.shapes if x.has_text_frame)
    assert "U = R × I" in every and "$" not in every and "\\" not in every
    b = bal(c, s)
    assert b["spent_usd"] == pytest.approx(0.16) and b["held_usd"] == 0
    assert c.get("/api/student/code/powerpoint/library", headers=H(s)).json()["items"][0]["job_id"] == j["job_id"]
    c.get(f"/api/student/code/powerpoint/jobs/{j['job_id']}/download", headers=H(s))
    assert bal(c, s)["spent_usd"] == pytest.approx(0.16)                 # downloading again is free
    _, other = phone(c, "PREMIUM", 5.0)
    assert c.get(f"/api/student/code/powerpoint/jobs/{j['job_id']}/download", headers=H(other)).status_code == 404


def test_pictures_are_in_the_file_and_in_the_price(p):
    c, say = p
    _, s = phone(c, "PREMIUM", 5.0)
    _, j = make(c, s, pictures=True)
    assert j["charged_usd"] == pytest.approx(2 * (0.08 + 3 * 0.034), abs=1e-4)
    f = c.get(f"/api/student/code/powerpoint/jobs/{j['job_id']}/download", headers=H(s))
    assert sum(1 for sl in Presentation(io.BytesIO(f.content)).slides for x in sl.shapes if x.shape_type == 13) == 3


@pytest.mark.parametrize("bad", ["not json at all", json.dumps({"title": "x", "slides": []}), RuntimeError("openrouter 503: down")])
def test_no_file_no_money(p, bad):
    c, say = p
    _, s = phone(c, "PREMIUM", 5.0)
    say["text"] = [bad]
    _, j = make(c, s)
    assert j["status"] == "failed" and "ما انخصم" in j["message"]
    b = bal(c, s)
    assert b["spent_usd"] == pytest.approx(0) and b["held_usd"] == 0 and b["left_usd"] == 5.0
    assert c.get(f"/api/student/code/powerpoint/jobs/{j['job_id']}/download", headers=H(s)).status_code == 409


def test_a_broken_first_attempt_is_not_on_the_student(p):
    c, say = p
    _, s = phone(c, "PREMIUM", 5.0)
    say["text"] = ["{", json.dumps(deck(), ensure_ascii=False)]
    _, j = make(c, s)
    assert j["status"] == "completed" and j["charged_usd"] == pytest.approx(0.16) and bal(c, s)["spent_usd"] == pytest.approx(0.16)


def test_a_file_that_fails_its_check_is_not_sold(p, monkeypatch):
    c, _ = p
    _, s = phone(c, "PREMIUM", 5.0)
    monkeypatch.setattr(pptx_deck, "build", lambda *a, **k: b"PK broken")
    _, j = make(c, s)
    assert j["status"] == "failed" and bal(c, s)["spent_usd"] == pytest.approx(0)


def test_paid_file_stays_downloadable_when_the_balance_is_finished(p):
    c, say = p
    _, s = phone(c, "PREMIUM", 0.28)
    say["cost"] = 0.14
    _, j = make(c, s)
    assert j["status"] == "completed"
    with wallet._engine().begin() as cx:
        from sqlalchemy import update
        import openrouter_student_keys as K
        cx.execute(update(K._codes).values(status="exhausted"))
    assert c.get(f"/api/student/code/powerpoint/jobs/{j['job_id']}/download", headers=H(s)).status_code == 200
    assert c.post("/api/student/code/powerpoint/generate", json=LESSON, headers=H(s)).status_code == 402


def test_long_text_stays_inside_the_slides():
    long = "كلمة طويلة في جملة " * 40
    d = deck(objectives=[long] * 5, summary=[long] * 6)
    d["slides"] = [{"type": "steps", "title": long, "steps": [{"title": long, "text": long}] * 5}, {"type": "compare", "title": "t", "a": {"title": long, "items": [long] * 5}, "b": {"title": long, "items": [long] * 5}},
                   {"type": "table", "title": "t", "columns": [long] * 5, "rows": [[long] * 5] * 7}, {"type": "activity", "title": "t", "text": long, "materials": [long] * 5, "minutes": "10", "result": long}] + d["slides"]
    assert pptx_deck.check(pptx_deck.build(pptx_deck.clean(d, "ar"), {"subject": long, "grade": "9"}))["slides"] > 12
