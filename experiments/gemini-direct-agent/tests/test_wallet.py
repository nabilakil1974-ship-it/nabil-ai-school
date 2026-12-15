"""The wallet, against fake providers only (fake OpenRouter, fake voice, fake exam maker, fake grader): no money, no network."""
import asyncio, json, uuid
import pytest

import main, tts, wallet, openrouter_student_keys as K
from test_student_codes import ADMIN, env, new  # noqa: F401  (the same fake OpenRouter + temporary database)

TEACHER = {"x-nabil-teacher": "a" * 32}


@pytest.fixture
def w(env, monkeypatch):
    monkeypatch.setenv("NABIL_WALLET", "on")
    monkeypatch.setenv("NABIL_WALLET_SECRET", "srv")
    return env


def phone(c, pkg="PREMIUM", amount=1.0):
    code = new(c, pkg, amount).json()["code"]
    return code, c.post("/api/student/code/activate", json={"code": code}).json()["session"]


def H(s, op=None, ok=False, **x):
    h = {"x-nabil-code-session": s, "x-nabil-op": op or uuid.uuid4().hex, **x}
    if ok:
        h["x-nabil-approve"] = "1"
    return h


def bal(c, s):
    return c.get("/api/admin/wallet/by-session", headers={"x-nabil-code-session": s, **ADMIN}).json()


def test_voice_runs_without_window_charged_once_after_success(w, monkeypatch):
    c, _, _ = w
    _, s = phone(c)
    calls = []

    async def fake_synth(t, v):
        calls.append(t)
        return b"MP3"
    monkeypatch.setattr(tts, "synth", fake_synth)
    op = uuid.uuid4().hex
    r = c.get("/api/tts", params={"t": "مرحبا " * 200, "v": "rami"}, headers={**TEACHER, **H(s, op)})
    assert r.status_code == 200 and r.content == b"MP3" and len(calls) == 1     # conversation/voice: no price window, it just runs
    b1 = bal(c, s)
    assert b1["platform_usd"] > 0 and b1["openrouter_usd"] == 0          # served free, still charged at the paid market price
    r = c.get("/api/tts", params={"t": "مرحبا " * 200, "v": "rami"}, headers={**TEACHER, **H(s, op, ok=True)})
    assert r.status_code == 200 and bal(c, s)["platform_usd"] == b1["platform_usd"]   # same operation again: no second charge


def test_failure_is_not_charged(w, monkeypatch):
    c, _, _ = w
    _, s = phone(c)

    async def broken(t, v):
        raise RuntimeError("down")
    monkeypatch.setattr(tts, "synth", broken)
    r = c.get("/api/tts", params={"t": "x" * 300}, headers={**TEACHER, **H(s, ok=True)})
    assert r.status_code == 503 and bal(c, s)["platform_usd"] == 0 and bal(c, s)["held_usd"] == 0


def test_fixed_exam_price_and_empty_wallet(w, monkeypatch):
    c, _, _ = w
    _, s = phone(c, "TEACHER", 1.0)
    monkeypatch.setattr(main, "API_KEY", "fake")

    class FakeExams:
        n = 0

        async def make(self, *a, **k):
            FakeExams.n += 1
            return {"id": FakeExams.n, "title": "t"}
    monkeypatch.setattr(main, "exam_store", lambda: FakeExams())
    body = {"grade": 9, "subject": "math", "custom_lessons": "الكسور"}
    r = c.post("/api/exams", json=body, headers={**TEACHER, **H(s)})
    assert r.status_code == 409 and "50%" in r.json()["detail"]["quote"]["text"]                 # 0.50 of 1 $ left, said as %
    assert c.post("/api/exams", json=body, headers={**TEACHER, **H(s, ok=True)}).status_code == 200
    assert c.post("/api/exams", json=body, headers={**TEACHER, **H(s, ok=True)}).status_code == 200
    b = bal(c, s)
    assert b["platform_usd"] == 1.0 and b["percent_left"] == 0 and b["status"] == "exhausted"
    r = c.post("/api/exams", json=body, headers={**TEACHER, **H(s, ok=True)})
    d = r.json()["detail"]
    assert r.status_code == 402 and d["wallet"] == "empty" and "70114995" in d["message"] and FakeExams.n == 2
    assert "usd" not in json.dumps(d) and "$" not in d["message"]


def test_two_phones_one_balance_no_overspend(w):
    """Ten requests at the same moment from two phones of one code: never more than the balance is reserved."""
    c, _, _ = w
    code, s1 = phone(c, "TEACHER", 1.0)
    s2 = c.post("/api/student/code/activate", json={"code": code}).json()["session"]
    r1, r2 = K.row_by_session(s1), K.row_by_session(s2)
    assert r1.id == r2.id

    async def go():
        async def one(i):
            try:
                await wallet.hold(r1 if i % 2 else r2, "exam_make", 1, f"op{i}", True)
                return 1
            except Exception:
                return 0
        return sum(await asyncio.gather(*[one(i) for i in range(10)]))
    assert asyncio.get_event_loop_policy().new_event_loop().run_until_complete(go()) == 2      # 1 $ / 0.50 $
    assert bal(c, s2)["held_usd"] == 1.0 and bal(c, s1)["available_usd"] == 0


def test_grading_priced_per_three_sheets_charged_for_read_sheets(w, monkeypatch):
    c, _, _ = w
    _, s = phone(c, "TEACHER", 5.0)
    monkeypatch.setattr(main, "API_KEY", "fake")
    monkeypatch.setattr(main, "_sheets_in_file", lambda eid, data, name: 7)           # 7 sheets in the scan → 3 packs
    monkeypatch.setattr(main, "_own", lambda ex, owner: None)

    class FakeExams:
        def get(self, eid):
            return {"id": eid}

        def start_grading(self, eid, data, name):
            return 11

        async def grade(self, bid, eid, data, name):
            return None

        def batch(self, bid):
            return {"status": "done", "results": [{}] * 5}                             # 2 sheets were unreadable
    monkeypatch.setattr(main, "exam_store", lambda: FakeExams())
    r = c.post("/api/exams/3/grade", content=b"%PDF", headers={**TEACHER, **H(s)})
    assert r.status_code == 409 and "45%" in r.json()["detail"]["quote"]["text"]                 # 3 packs = 2.25 of 5 $
    r = c.post("/api/exams/3/grade", content=b"%PDF", headers={**TEACHER, **H(s, ok=True)})
    assert r.status_code == 200
    import time
    for _ in range(50):                                                                   # grading runs in the background
        b = bal(c, s)
        if b["held_usd"] == 0:
            break
        time.sleep(0.05)
    assert b["platform_usd"] == 1.5 and b["held_usd"] == 0                              # 5 read sheets = 2 packs


def test_package_and_admin_and_off(w, monkeypatch):
    c, _, _ = w
    _, s = phone(c, "PLUS", 1.0)
    monkeypatch.setattr(main, "API_KEY", "fake")
    r = c.post("/api/exams", json={"grade": 9, "subject": "math", "custom_lessons": "x"}, headers={**TEACHER, **H(s, ok=True)})
    assert r.status_code == 403 and r.json()["detail"]["wallet"] == "package"
    calls = []

    async def fake_synth(t, v):
        calls.append(t)
        return b"A"
    monkeypatch.setattr(tts, "synth", fake_synth)
    assert c.get("/api/tts", params={"t": "x"}, headers=ADMIN).status_code == 200                  # Ustaz Nabil himself
    monkeypatch.setenv("NABIL_WALLET", "off")
    assert c.get("/api/tts", params={"t": "x"}, headers=TEACHER).status_code == 200                # switched off: as before


def test_server_hold_settle_needs_secret_and_counts_openrouter(w, monkeypatch):
    c, fake, _ = w
    _, s = phone(c, "PREMIUM", 2.0)
    assert c.post("/api/wallet/hold", json={"session": s, "service": "ask"}).status_code == 403
    sec = {"x-nabil-wallet-secret": "srv"}
    r = c.post("/api/wallet/hold", headers=sec, json={"session": s, "service": "exam_make", "op": "o0"})
    d = r.json()["detail"]
    assert r.status_code == 409 and "$" not in json.dumps(d, ensure_ascii=False) and "من رصيدك الباقي" in d["quote"]["text"]
    assert c.post("/api/wallet/hold", headers=sec, json={"session": s, "service": "ask", "op": "o1", "approved": True}).status_code == 200
    r = c.post("/api/wallet/settle", headers=sec, json={"session": s, "op": "o1", "service": "ask", "ok": True, "in_chars": 3000, "out_chars": 6000, "provider": "gemini-free"}).json()
    assert r["charged"] > 0
    again = c.post("/api/wallet/settle", headers=sec, json={"session": s, "op": "o1", "service": "ask", "ok": True, "in_chars": 3000, "out_chars": 6000}).json()
    assert again["charged"] == 0                                                                    # no double charge
    hdr = H(s, ok=True)
    c.post("/api/student/code/ask", headers=hdr, json={"question": "سؤال"})                        # 0.5 $ on the student's own key
    b = bal(c, s)
    assert b["openrouter_usd"] == 0.5 and b["spent_usd"] == pytest.approx(0.5 + b["platform_usd"])  # one ledger
    rep = c.get("/api/admin/wallet/report", headers=ADMIN).json()
    assert rep["codes"][0]["spent_usd"] == pytest.approx(b["spent_usd"]) and "ask" in rep["services"]


def test_admin_edits_prices_and_table(w):
    c, _, _ = w
    assert c.get("/api/admin/wallet/prices").status_code == 403
    r = c.put("/api/admin/wallet/prices", headers=ADMIN, json={"prices": {"lesson_prep": {"price": 0.6}}, "rates": {"text_out": 3.0}}).json()
    assert r["prices"]["lesson_prep"]["price"] == 0.6 and r["rates"]["text_out"] == 3.0
    row = [x for x in r["table"] if x["service"] == "lesson_prep"][0]
    assert row["margin_paid"] == pytest.approx(0.6 - 0.016)
    assert c.put("/api/admin/wallet/prices", headers=ADMIN, json={"prices": {"exam_grade": {"price": -1}}}).status_code == 400
    assert "price" not in c.get("/api/wallet/prices").json()["services"]["lesson_prep"]             # no dollars in public
    _, s = phone(c, "TEACHER", 6.0)
    mine = c.get("/api/wallet/my-prices", headers={"x-nabil-code-session": s}).json()
    assert {"label": "تحضير درس", "percent": "10%"} in mine["fixed"] and "$" not in json.dumps(mine, ensure_ascii=False)
    b = c.get("/api/wallet/balance", headers={"x-nabil-code-session": s}).json()
    assert b["percent_left"] == 100 and not any("usd" in k for k in b)


def test_admin_sees_student_name_and_key_name(w):
    c, _, _ = w
    r = c.post("/api/admin/openrouter/codes", headers=ADMIN, json={"package": "PRO", "amount": 3, "request_id": uuid.uuid4().hex, "student_name": "علي حسن"}).json()
    assert r["student_name"] == "علي حسن" and r["key_name"] == "nabil-1"
    assert c.post(f"/api/admin/openrouter/codes/{r['id']}/name", headers=ADMIN, json={"student_name": "علي ح."}).status_code == 200
    row = [x for x in c.get("/api/admin/openrouter/codes", headers=ADMIN).json()["codes"] if x["id"] == r["id"]][0]
    assert row["student_name"] == "علي ح." and row["code"] == r["code"]


def test_old_table_gets_the_name_column_in_place(monkeypatch, tmp_path):
    """The live database already has nabil_access_codes without student_name: it is added, the rows stay."""
    import accounts, auth_routes
    from sqlalchemy import create_engine, text, inspect
    url = "sqlite:///" + str(tmp_path / "old.db")
    e = create_engine(url)
    with e.begin() as cx:
        cx.execute(text("CREATE TABLE nabil_access_codes (id INTEGER PRIMARY KEY, request_id VARCHAR(64), package VARCHAR(16), limit_usd FLOAT, code_hash VARCHAR(64), code_encrypted VARCHAR(512), key_name VARCHAR(80), key_hash VARCHAR(128), key_encrypted VARCHAR(2048), status VARCHAR(16), session_hash VARCHAR(64), spent_usd FLOAT, checked_at DATETIME, created_at DATETIME, activated_at DATETIME)"))
        cx.execute(text("INSERT INTO nabil_access_codes (id, request_id, package, limit_usd, code_hash, code_encrypted, status, created_at) VALUES (1,'r','PRO',1,'h','x','new','2026-12-15')"))
    auth_routes.use_store(accounts.Store(url))
    eng = K._engine()
    assert "student_name" in {x["name"] for x in inspect(eng).get_columns("nabil_access_codes")}
    with eng.connect() as cx:
        assert cx.execute(text("SELECT count(*) FROM nabil_access_codes")).scalar() == 1


def test_keys_numbered_in_order_and_a_failed_number_is_reused(w):
    c, fake, _ = w
    names = [new(c, p, 2).json()["key_name"] for p in ("PLUS", "PRO", "TEACHER")]
    assert names == ["nabil-1", "nabil-2", "nabil-3"] and [k["name"] for k in fake.keys.values()] == names
    fake.fail_next = 500
    assert new(c).status_code == 502
    assert new(c).json()["key_name"] == "nabil-4"


def test_markup_gives_a_margin_and_admin_can_change_it(w):
    c, _, _ = w
    t = {x["service"]: x for x in c.get("/api/admin/wallet/prices", headers=ADMIN).json()["table"]}
    assert t["ask"]["price"] == pytest.approx(2 * t["ask"]["real_paid"], rel=1e-3) and t["ask"]["margin_pct_paid"] == pytest.approx(50, abs=0.2)
    r = c.put("/api/admin/wallet/prices", headers=ADMIN, json={"prices": {"ask": {"markup": 4, "max": 0.1}, "live": {"price": 0.75}}}).json()
    t = {x["service"]: x for x in r["table"]}
    assert t["ask"]["margin_pct_paid"] == pytest.approx(75, abs=0.2) and t["live"]["margin_paid"] == pytest.approx(0.38)
    assert c.put("/api/admin/wallet/prices", headers=ADMIN, json={"prices": {"ask": {"markup": 0.5}}}).status_code == 400
    _, s = phone(c)
    sec = {"x-nabil-wallet-secret": "srv"}
    c.post("/api/wallet/hold", headers=sec, json={"session": s, "service": "ask", "op": "m1", "approved": True})
    r = c.post("/api/wallet/settle", headers=sec, json={"session": s, "op": "m1", "service": "ask", "ok": True, "in_chars": 3000, "out_chars": 2400}).json()
    rep = c.get("/api/admin/wallet/report", headers=ADMIN).json()["services"]["ask"]
    assert rep["revenue"] == pytest.approx(4 * rep["real_cost"], rel=1e-3)      # charged ×4, real cost = market


def test_numbering_continues_after_old_names(w):
    c, _, store = w
    from sqlalchemy import update
    new(c, "PRO", 1)
    with K._engine().begin() as cx:                                             # as on the live service: old-style names
        cx.execute(update(K._codes).values(key_name="nabil-premium-00002"))
    assert new(c, "PRO", 1).json()["key_name"] == "nabil-3"


def test_paying_code_speaks_on_its_own_key_and_wallet_adds_only_the_margin(w, monkeypatch):
    """A code holder gets Nabil's good voice on the code's OWN OpenRouter key, no class PIN; OpenRouter counts the market
    cost on that key, the wallet adds only the markup on top (no double charge)."""
    import lesson_audio
    c, fake, _ = w
    _, s = phone(c, "PREMIUM", 5.0)
    used = []

    async def fake_pcm(key, text):
        used.append(key)
        return b"PCM"
    monkeypatch.setattr(main, "API_KEY", "free-key")
    monkeypatch.setattr(lesson_audio, "openrouter_pcm", fake_pcm)
    monkeypatch.setattr(lesson_audio, "mp3_of", lambda pcm: b"MP3")
    main._GEM_CACHE.clear()
    r = c.get("/api/tts", params={"t": "أهلا يا شباب " * 40, "v": "gemini"}, headers={**TEACHER, **H(s)})
    assert r.status_code == 200 and r.content == b"MP3"
    assert used == [list(fake.keys.values())[0]["key"]]                                   # the code's own key, no PIN
    import wallet as W
    with W._engine().connect() as cx:
        op = cx.execute(W.select(W.ops).where(W.ops.c.status == "charged")).first()
    assert op.provider == "openrouter-code-key" and op.key_cost_usd > 0
    assert op.platform_usd == pytest.approx(op.price_usd - op.key_cost_usd) and op.price_usd == pytest.approx(2 * op.key_cost_usd, rel=1e-3)
