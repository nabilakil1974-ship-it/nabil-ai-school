"""PowerPoint through a fake OpenRouter (Responses API + hosted shell + container files): the file must really arrive and open, the student is
charged 2 × the real cost only then, nothing for a failure, and every step is in the developer's log."""
import io, json, time, uuid
import pytest
from pptx import Presentation
from pptx.util import Inches

import powerpoint, wallet
from test_student_codes import ADMIN, env, new  # noqa: F401
from test_wallet import H, bal, phone, w  # noqa: F401

LESSON = {"title": "الأعداد الأولية", "subject": "رياضيات", "grade": "السادس الأساسي", "language": "ar", "pictures": False}


def pptx(slides=14, picture=False, empty=None, outside=None, text="شرح الفكرة بجملة واضحة ومثال محلول"):
    p = Presentation()
    for i in range(slides):
        s = p.slides.add_slide(p.slide_layouts[6])
        if i != empty:
            s.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(1)).text_frame.text = f"NABIL AI {text} {i}"
        if i == outside:
            s.shapes.add_textbox(Inches(9), Inches(1), Inches(6), Inches(1)).text_frame.text = "برّا"
        if picture and i == 2:
            from PIL import Image
            b = io.BytesIO(); Image.new("RGB", (320, 180), (9, 99, 200)).save(b, "PNG"); b.seek(0)
            s.shapes.add_picture(b, Inches(1), Inches(3), Inches(3.2), Inches(1.8))
        s.notes_slide.notes_text_frame.text = "ملاحظة للأستاذ: اسأل التلاميذ ثم أعطهم الوقت الكافي"
    b = io.BytesIO(); p.save(b)
    return b.getvalue()


def shell(i, out="ok", code=0, **k):
    """The bundled item OpenRouter really returns (type, status, output, container_id, files)."""
    return {"type": "response.output_item.done", "item": {"type": "openrouter:shell", "id": f"sh_{i}", "status": "completed", "action": {"commands": [f"node s{i}.js"]}, "container_id": "cntr_1",
            "output": [{"stdout": out, "stderr": "" if not code else "SyntaxError", "outcome": {"type": "exit", "exit_code": code}}], "files": [{"file_id": "cfile_js", "filename": "kit.js"}], **k}}


def done(text='{"ok":true,"slides":14,"images":0}', cost=0.6, **k):
    return {"type": "response.completed", "response": {"id": "resp_1", "usage": {"input_tokens": 90000, "output_tokens": 20000, "cost": cost}, "output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}], **k}}


class R:
    def __init__(self, j=None, content=b"", status=200):
        self.status_code, self._j, self.content, self.text = status, j, content or json.dumps(j or {}).encode(), ""

    def json(self):
        return self._j


@pytest.fixture
def p(w, monkeypatch):
    say = {"turns": [[shell(1), shell(2), done()]], "files": [pptx()], "bodies": [], "got": []}

    async def stream(key, body):
        say["bodies"].append(json.loads(json.dumps(body)))
        turn = say["turns"].pop(0) if len(say["turns"]) > 1 else say["turns"][0]
        for ev in [{"type": "nabil.open", "status": 200, "request_id": "gen-1"}] + list(turn):
            if isinstance(ev, Exception):
                raise ev
            yield ev

    async def get(key, path, params=None):
        say["got"].append(path)
        if path.endswith("/files"):                                  # the first page holds only other files, as with npm's flood
            if not (params or {}).get("after"):
                return R({"data": [{"id": f"cfile_{i}", "path": f"x/{i}.js"} for i in range(10)], "has_more": True, "last_id": "cfile_9"})
            return R({"data": [{"id": "cfile_p", "path": "outputs/NABIL_AI_Lesson.pptx", "created_at": 5}] if say["files"][0] else [], "has_more": False, "last_id": None})
        return R(content=say["files"].pop(0) if len(say["files"]) > 1 else say["files"][0])

    async def chat(key, body, timeout):
        if "modalities" in body:
            from PIL import Image
            import base64
            b = io.BytesIO(); Image.new("RGB", (320, 180), (9, 99, 200)).save(b, "PNG")
            return {"choices": [{"message": {"images": [{"image_url": {"url": "data:image/png;base64," + base64.b64encode(b.getvalue()).decode()}}]}}], "usage": {"cost": 0.04}}
        return {"choices": [{"message": {"content": json.dumps({"images": [{"prompt": "eggs sorted in boxes on a table " + str(i), "use": "صورة"} for i in range(3)]})}}], "usage": {"cost": 0.001}}

    async def quick(_):
        return None
    real = powerpoint.asyncio.sleep
    monkeypatch.setattr(powerpoint, "_stream", stream); monkeypatch.setattr(powerpoint, "_get", get); monkeypatch.setattr(powerpoint, "_chat", chat)
    monkeypatch.setattr(powerpoint.asyncio, "sleep", lambda s, *a: real(0 if s >= 1 else s, *a))
    with w[0] as c:                                                    # one server loop for the whole test, as in real life
        yield c, say


def make(c, s, **k):
    op, body = uuid.uuid4().hex, {**LESSON, **k}
    r = c.post("/api/student/code/powerpoint/generate", json=body, headers=H(s, op))
    assert r.status_code == 409, r.text                                # it takes a big share of 5 $: confirmed in %, without money
    text = r.json()["detail"]["quote"]["text"]
    assert "٪" in text and "$" not in text
    r = c.post("/api/student/code/powerpoint/generate", json=body, headers=H(s, op, ok=True))
    assert r.status_code == 200, r.text
    again = c.post("/api/student/code/powerpoint/generate", json=body, headers=H(s, op, ok=True)).json()
    assert again["job_id"] == r.json()["job_id"]                        # pressed twice: one lesson, one price
    for _ in range(200):
        j = c.get(f"/api/student/code/powerpoint/jobs/{r.json()['job_id']}", headers=H(s)).json()
        if j["status"] in ("completed", "failed"):
            return j
        time.sleep(0.05)
    raise AssertionError(j)


def steps(c, j):
    r = c.get(f"/api/admin/powerpoint/jobs/{j['job_id']}", headers=ADMIN)
    assert r.status_code == 200
    return r.json()["steps"]


def test_file_from_the_container_then_twice_the_cost(p):
    c, say = p
    _, s = phone(c, "PREMIUM", 5.0)
    j = make(c, s)
    assert j["status"] == "completed" and j["slides"] == 14 and "progress" not in j and "charged_usd" not in j
    f = c.get(f"/api/student/code/powerpoint/jobs/{j['job_id']}/download", headers=H(s))
    assert f.content == say["files"][0] and len(Presentation(io.BytesIO(f.content)).slides) == 14     # the very file that came, untouched
    b = bal(c, s)
    assert b["spent_usd"] == pytest.approx(1.2) and b["held_usd"] == 0
    body = say["bodies"][0]
    tool = body["tools"][0]
    assert body["model"] == "anthropic/claude-sonnet-4.5" and tool["type"] == "openrouter:shell" and tool["parameters"]["environment"]["type"] == "container_auto"
    assert body["tool_choice"] == "auto" and "registry.npmjs.org" in tool["parameters"]["environment"]["network_policy"]["allowed_domains"]
    assert "CRDP" in body["instructions"] and "PptxGenJS" in body["instructions"] and "الأعداد الأولية" in json.dumps(body["input"], ensure_ascii=False)
    done_stages = {x["stage"] for x in steps(c, j) if x["ok"]}
    assert set(range(1, 14)) <= done_stages
    assert c.get(f"/api/admin/powerpoint/jobs/{j['job_id']}", headers=H(s)).status_code in (401, 403)      # never for students
    c.get(f"/api/student/code/powerpoint/jobs/{j['job_id']}/download", headers=H(s))
    assert bal(c, s)["spent_usd"] == pytest.approx(1.2)                  # downloading again is free
    _, other = phone(c, "PREMIUM", 5.0)
    assert c.get(f"/api/student/code/powerpoint/jobs/{j['job_id']}/download", headers=H(other)).status_code == 404


def test_missing_file_is_repaired_in_the_same_container(p):
    c, say = p
    _, s = phone(c, "PREMIUM", 5.0)
    say["turns"] = [[shell(1, code=1), done("تم إنشاء العرض", 0.3)], [shell(3), done(cost=0.2)]]
    real = powerpoint._fetch_file
    n = {"i": 0}

    async def once(jid, key, cs):
        n["i"] += 1
        if n["i"] == 1:
            raise RuntimeError("الحاوية cntr_1 فيها 10 ملف وما فيها PPTX")
        return await real(jid, key, cs)
    powerpoint._fetch_file = once
    try:
        j = make(c, s)
    finally:
        powerpoint._fetch_file = real
    assert j["status"] == "completed" and bal(c, s)["spent_usd"] == pytest.approx(1.0)
    env2 = say["bodies"][1]["tools"][0]["parameters"]["environment"]
    ask = json.dumps(say["bodies"][1]["input"], ensure_ascii=False)
    assert env2["type"] == "container_reference" and env2["container_id"] == "cntr_1" and "ما فيها PPTX" in ask and "SyntaxError" in ask
    log = " ".join(x["detail"] for x in steps(c, j))
    assert "SyntaxError" in log and "node s1.js" in log and "exit 1" in log


@pytest.mark.parametrize("turns,files", [
    ([[done("أنشأت العرض بنجاح")]], [b""]),                                             # HTTP 200, a nice answer, no shell call, no file
    ([[shell(1), done()]], [b"PK broken"]), ([[shell(1), done()]], [pptx(slides=4)]), ([[shell(1), done()]], [pptx(empty=3)]),
    ([[powerpoint.Refused(402, "more credits")]], [pptx()]), ([[shell(1), powerpoint.httpx.ReadTimeout("x")]], [b""]),
    ([[shell(1), {"type": "response.failed", "response": {"error": {"message": "boom"}}}]], [b""])])
def test_no_valid_file_no_money(p, turns, files):
    c, say = p
    _, s = phone(c, "PREMIUM", 5.0)
    say["turns"], say["files"] = turns, files
    j = make(c, s)
    assert j["status"] == "failed" and "كلفة المحاولة" in j["message"]
    b = bal(c, s)
    assert b["platform_usd"] == pytest.approx(0) and b["held_usd"] == 0 and b["spent_usd"] == b["openrouter_usd"]      # no profit on a failure, and no loss
    assert c.get(f"/api/student/code/powerpoint/jobs/{j['job_id']}/download", headers=H(s)).status_code == 409
    last = steps(c, j)[-1]
    assert last["stage"] == 13 and not last["ok"] and "فشل" in last["detail"]


def test_connection_cut_after_the_file_was_made(p):
    c, say = p
    _, s = phone(c, "PREMIUM", 5.0)
    say["turns"] = [[shell(1), powerpoint.httpx.ReadError("cut")]]
    j = make(c, s)
    assert j["status"] == "completed" and bal(c, s)["spent_usd"] > 0       # the container is known, so the file is still collected; the cost is estimated


def test_pictures_are_made_and_handed_over(p, monkeypatch):
    c, say = p
    monkeypatch.setenv("NABIL_PUBLIC_URL", "https://codes.example.com")
    _, s = phone(c, "PREMIUM", 5.0)
    say["files"] = [pptx(picture=True)]
    j = make(c, s, pictures=True)
    assert j["status"] == "completed" and bal(c, s)["spent_usd"] == pytest.approx(2 * (0.6 + 3 * 0.04 + 0.001), abs=1e-4)
    body = say["bodies"][0]
    assert "https://codes.example.com/api/powerpoint/assets/" in json.dumps(body["input"]) and "codes.example.com" in body["tools"][0]["parameters"]["environment"]["network_policy"]["allowed_domains"]
    assert not powerpoint._ASSETS                                          # the private links die with the job


def test_container_ids_and_faults():
    nested = {"item": {"type": "shell_call_output", "output": json.dumps({"container_id": "cntr_9", "files": []})}}
    assert powerpoint._containers(nested) == ["cntr_9"]
    assert powerpoint._containers([shell(1), {"a": {"container_id": "cntr_2"}}])[-1] == "cntr_2"
    assert powerpoint.check(pptx())["faults"] == []
    assert any("برّا" in f for f in powerpoint.check(pptx(outside=2))["faults"])
    assert any("مقطّعة" in f for f in powerpoint.check(pptx(text="\uFE8D\uFEDF\uFEAA\uFEAD\uFEB1"))["faults"])
    assert any("ما لازم" in f for f in powerpoint.check(pptx(text="made by Claude"))["faults"])


def test_job_stopped_by_sleep_gives_the_money_back_at_once(p, monkeypatch):
    c, say = p
    _, s = phone(c, "PREMIUM", 5.0)

    async def dies(*a):                                                # the process went away in the middle: nothing more is ever written
        return None
    monkeypatch.setattr(powerpoint, "_run", dies)
    r = c.post("/api/student/code/powerpoint/generate", json=LESSON, headers=H(s, "sleep-op", ok=True)).json()
    url = f"/api/student/code/powerpoint/jobs/{r['job_id']}"
    assert c.get(url, headers=H(s)).json()["status"] == "queued" and bal(c, s)["held_usd"] > 0
    from datetime import timedelta
    powerpoint._set(r["job_id"], message="x")
    with powerpoint._engine().begin() as db:
        db.execute(powerpoint.update(powerpoint.jobs).where(powerpoint.jobs.c.id == r["job_id"]).values(updated_at=powerpoint._now() - timedelta(seconds=120)))
    j = c.get(url, headers=H(s)).json()
    assert j["status"] == "failed"
    b = bal(c, s)
    assert b["held_usd"] == 0 and b["left_usd"] == 5.0
