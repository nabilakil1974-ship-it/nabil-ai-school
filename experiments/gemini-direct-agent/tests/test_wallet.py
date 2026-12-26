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


def by_hand(c, **prices):
    assert c.put("/api/admin/wallet/prices", headers=ADMIN, json={"prices": {k: {"price": v} for k, v in prices.items()}}).status_code == 200


def test_voice_runs_without_window_charged_once_after_success(w, monkeypatch):
    c, _, _ = w
    _, s = phone(c)
    calls = []

    async def pcm(key, t, info=None):
        calls.append(key)
        return b"\0\0" * 2400

    async def never(*a):
        raise AssertionError("a code never hears Rami or the free voice")
    monkeypatch.setattr(main.lesson_audio, "openrouter_pcm", pcm); monkeypatch.setattr(main.lesson_audio, "mp3_of", lambda p: b"MP3")
    monkeypatch.setattr(tts, "synth", never); monkeypatch.setattr(main.lesson_audio, "gemini_pcm", never)
    op, text = uuid.uuid4().hex, "مرحبا " * 200
    r = c.get("/api/tts", params={"t": text, "v": "rami"}, headers={**TEACHER, **H(s, op)})
    assert r.status_code == 200 and r.content == b"MP3" and len(calls) == 1 and calls[0].startswith("sk-")     # no window, on the code's own key
    b1 = bal(c, s)
    assert b1["spent_usd"] > 0 and b1["platform_usd"] == pytest.approx(b1["openrouter_usd"], rel=0.02)      # 2 × the cost
    r = c.get("/api/tts", params={"t": text, "v": "rami"}, headers={**TEACHER, **H(s, op, ok=True)})
    assert r.status_code == 200 and bal(c, s)["spent_usd"] == b1["spent_usd"]   # same operation again: no second charge


def test_code_voice_tries_twice_then_says_no_and_takes_nothing(w, monkeypatch):
    c, _, _ = w
    _, s = phone(c)
    n = []

    async def down(key, t, info=None):
        n.append(1)
        raise RuntimeError("503")

    async def never(*a):
        raise AssertionError("no other voice")
    monkeypatch.setattr(main.lesson_audio, "openrouter_pcm", down); monkeypatch.setattr(main.lesson_audio, "gemini_pcm", never); monkeypatch.setattr(tts, "synth", never)
    r = c.get("/api/tts", params={"t": "جملة ما بتوصل", "v": "gemini"}, headers={**TEACHER, **H(s)})
    assert r.status_code == 503 and len(n) == 2 and bal(c, s)["spent_usd"] == 0 and bal(c, s)["held_usd"] == 0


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
    by_hand(c, exam_make=0.5)
    body = {"grade": 9, "subject": "math", "custom_lessons": "الكسور"}
    r = c.post("/api/exams", json=body, headers={**TEACHER, **H(s)})
    assert r.status_code == 409 and "50٪ من رصيدك" in r.json()["detail"]["quote"]["text"] and "$" not in r.json()["detail"]["quote"]["text"]
    assert c.post("/api/exams", json=body, headers={**TEACHER, **H(s, ok=True)}).status_code == 200
    assert c.post("/api/exams", json=body, headers={**TEACHER, **H(s, ok=True)}).status_code == 200
    b = bal(c, s)
    assert b["platform_usd"] == 1.0 and b["percent_left"] == 0 and b["status"] == "exhausted"
    r = c.post("/api/exams", json=body, headers={**TEACHER, **H(s, ok=True)})
    d = r.json()["detail"]
    assert r.status_code == 402 and d["wallet"] == "empty" and FakeExams.n == 2
    assert "$" not in d["message"]


def test_two_phones_one_balance_no_overspend(w):
    """Ten requests at the same moment from two phones of one code: never more than the balance is reserved."""
    c, _, _ = w
    by_hand(c, exam_make=0.5)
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


def test_grading_by_hand_price_charged_for_read_sheets(w, monkeypatch):
    c, _, _ = w
    c.put("/api/admin/wallet/prices", headers=ADMIN, json={"prices": {"exam_grade": {"price": 0.75, "per": 3}}})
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
    assert r.status_code == 409 and "45٪" in r.json()["detail"]["quote"]["text"]                 # 3 packs = 2.25 of 5 $
    r = c.post("/api/exams/3/grade", content=b"%PDF", headers={**TEACHER, **H(s, ok=True)})
    assert r.status_code == 200
    import time
    for _ in range(200):                                                                  # grading runs in the background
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
    # 24/12/2026: no package limits any more — a PLUS code reaches every service, only its balance limits it
    assert not (r.status_code == 403 and isinstance(r.json().get("detail"), dict) and r.json()["detail"].get("wallet") == "package")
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
    r = c.post("/api/wallet/hold", headers=sec, json={"session": s, "service": "exam_make", "units": 10, "op": "o0"})
    d = r.json()["detail"]
    assert r.status_code == 409 and "٪" in d["quote"]["text"] and "$" not in d["quote"]["text"] and "left_usd" not in d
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
    assert row["margin_paid"] == pytest.approx(0.6 - 0.03)
    assert c.put("/api/admin/wallet/prices", headers=ADMIN, json={"prices": {"exam_grade": {"price": -1}}}).status_code == 400
    assert "price" not in c.get("/api/wallet/prices").json()["services"]["lesson_prep"]             # no dollars in public
    _, s = phone(c, "TEACHER", 6.0)
    assert c.get("/api/wallet/my-prices", headers={"x-nabil-code-session": s}).status_code == 404            # no price list any more
    b = c.get("/api/wallet/balance", headers={"x-nabil-code-session": s}).json()
    # Ustaz Nabil 25/12: the student sees what is left in dollars (of what he paid); still no price list
    assert b["percent_left"] == 100 and b["left_usd"] == pytest.approx(6.0) and not any("price" in x for x in b["recent"])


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


def test_every_price_is_twice_the_real_cost(w):
    c, _, _ = w
    t = {x["service"]: x for x in c.get("/api/admin/wallet/prices", headers=ADMIN).json()["table"]}
    for k in ("ask", "read", "voice", "images", "lesson_prep", "exam_make", "exam_grade", "live", "saved_lesson", "ready_prep", "ready_exam", "question_model"):
        assert t[k]["price"] == pytest.approx(2 * t[k]["real_paid"], abs=2e-4), k
    assert t["saved_lesson"]["price"] == 0.10                                       # ready things too: 2 × what making it on OpenRouter would cost
    _, s = phone(c)
    sec = {"x-nabil-wallet-secret": "srv"}

    def run(op, **k):
        assert c.post("/api/wallet/hold", headers=sec, json={"session": s, "service": "ask", "op": op}).status_code == 200
        return c.post("/api/wallet/settle", headers=sec, json={"session": s, "op": op, "service": "ask", "ok": True, "in_chars": 3000, "out_chars": 2400, **k}).json()
    assert run("a", real_cost=0.004, key_cost=0.004)["charged"] == pytest.approx(0.008)              # measured on the student's key
    b = bal(c, s)
    assert b["openrouter_usd"] == pytest.approx(0.004) and b["platform_usd"] == pytest.approx(0.004)  # known at once, before OpenRouter's counter moves
    assert run("b", real_cost=0.05, key_cost=0.05)["charged"] == pytest.approx(0.10)                  # a long answer above the reservation: still × 2
    assert run("g", real_cost=0.002)["charged"] == pytest.approx(0.004)                               # Gemini fallback: same wallet, same rule
    assert c.put("/api/admin/wallet/prices", headers=ADMIN, json={"rates": {"multiplier": 4}}).status_code == 200
    assert run("d", real_cost=0.001)["charged"] == pytest.approx(0.004)
    assert c.put("/api/admin/wallet/prices", headers=ADMIN, json={"rates": {"multiplier": 0.5}}).status_code == 400


def test_old_saved_markup_and_prices_do_not_override_the_rule(w):
    """The live database may hold prices saved from the old admin page (×2, fixed 0.75)."""
    c, _, _ = w
    from sqlalchemy import insert
    with wallet._engine().begin() as cx:
        cx.execute(insert(wallet.settings).values(key="prices", value=json.dumps({"ask": {"markup": 2, "max": 0.02}, "exam_grade": {"price": 0.75, "per": 3}})))
    t = {x["service"]: x for x in wallet.price_table()}
    assert t["exam_grade"]["price"] == pytest.approx(2 * t["exam_grade"]["real_paid"]) and t["ask"]["price"] == pytest.approx(2 * t["ask"]["real_paid"], abs=2e-4)


def test_grading_price_follows_measured_cost_under_an_approved_ceiling(w):
    c, _, _ = w
    _, s = phone(c, "TEACHER", 20.0)
    sec = {"x-nabil-wallet-secret": "srv"}
    r = c.post("/api/wallet/hold", headers=sec, json={"session": s, "service": "exam_grade", "units": 40, "op": "x"})
    text = r.json()["detail"]["quote"]["text"]
    assert r.status_code == 409 and "حوالي 9٪" in text and "يتخطّى 14٪" in text and "$" not in text       # 40 students × 2 × 0.022 of 20 $, never above 0.08 a student
    r = c.post("/api/wallet/hold", headers=sec, json={"session": s, "service": "exam_grade", "units": 2, "op": "y"})
    assert r.status_code == 200 and r.json()["held"] == pytest.approx(0.132)                              # a small one: silent
    c.post("/api/wallet/settle", headers=sec, json={"session": s, "op": "y", "service": "exam_grade", "ok": False})

    def grade(op, usd, units=1):
        assert c.post("/api/wallet/hold", headers=sec, json={"session": s, "service": "exam_grade", "units": units, "op": op, "approved": True}).status_code == 200
        return c.post("/api/wallet/settle", headers=sec, json={"session": s, "op": op, "service": "exam_grade", "ok": True, "units": units, "real_cost": usd, "key_cost": usd}).json()["charged"]
    assert grade("g1", 0.03) == pytest.approx(0.06)
    assert grade("g2", 0.05) == pytest.approx(0.08)                                                  # the cap of one student
    assert grade("g4", 0.30) == pytest.approx(0.30)                                                  # but never under what OpenRouter took
    assert grade("g3", 0.03, 1) == pytest.approx(0.06)
    assert wallet.config()["prices"]["exam_grade"]["real"] == pytest.approx(0.41 / 4, abs=1e-5)         # the next quote uses the measured average


def test_balance_checked_with_openrouter_before_every_request_and_stops_at_zero(w):
    c, fake, _ = w
    _, s = phone(c, "PREMIUM", 1.0)
    sec = {"x-nabil-wallet-secret": "srv"}
    key = list(fake.keys.values())[0]["key"]
    n = sum(1 for x in fake.calls if x[1] == "/key")
    hold = lambda op, service="ask": c.post("/api/wallet/hold", headers=sec, json={"session": s, "service": service, "op": op})
    assert hold("h1").status_code == 200 and sum(1 for x in fake.calls if x[1] == "/key") == n + 1
    c.post("/api/wallet/settle", headers=sec, json={"session": s, "op": "h1", "service": "ask", "ok": False})
    fake.usage[key] = 0.988                                                                           # almost nothing left
    r = c.post("/api/wallet/hold", headers=sec, json={"session": s, "service": "ask", "op": "h2"})
    assert r.status_code == 200 and r.json()["held"] == pytest.approx(0.012)                          # the last question runs on what is left
    t = c.post("/api/wallet/settle", headers=sec, json={"session": s, "op": "h2", "service": "ask", "ok": True, "real_cost": 0.040, "key_cost": 0.010}).json()
    assert t["percent_left"] == 0 and t["charged"] == pytest.approx(0.012)
    fake.usage[key] = 1.0                                                                             # OpenRouter's own counter caught up
    r = hold("h3")
    assert r.status_code == 402 and r.json()["detail"]["wallet"] == "empty"
    assert c.get("/api/wallet/balance", headers={"x-nabil-code-session": s}).json()["percent_left"] == 0
    assert c.post("/api/internal/student/openrouter-key", headers={**sec, "x-nabil-code-session": s}).status_code == 402


def test_spent_elsewhere_on_the_key_is_seen_before_the_request(w):
    c, fake, _ = w
    _, s = phone(c, "PREMIUM", 1.0)
    fake.usage[list(fake.keys.values())[0]["key"]] = 1.0
    r = c.post("/api/wallet/hold", headers={"x-nabil-wallet-secret": "srv"}, json={"session": s, "service": "ask", "op": "z"})
    assert r.status_code == 402


def test_failed_request_costs_only_what_openrouter_took(w):
    c, fake, _ = w
    _, s = phone(c, "PREMIUM", 1.0)
    sec = {"x-nabil-wallet-secret": "srv"}
    c.post("/api/wallet/hold", headers=sec, json={"session": s, "service": "ask", "op": "f"})
    fake.usage[list(fake.keys.values())[0]["key"]] = 0.01
    c.post("/api/wallet/settle", headers=sec, json={"session": s, "op": "f", "service": "ask", "ok": False, "real_cost": 0.01, "key_cost": 0.01})
    c.get("/api/wallet/balance", headers={"x-nabil-code-session": s})
    assert bal(c, s)["left_usd"] == pytest.approx(0.99) and bal(c, s)["platform_usd"] == pytest.approx(0)      # 1 ×, no profit, and not on Ustaz Nabil


def test_phone_number_finds_the_code(w):
    c, _, _ = w
    r = c.post("/api/admin/openrouter/codes", headers=ADMIN, json={"package": "PRO", "amount": 3, "request_id": uuid.uuid4().hex, "student_name": "سارة", "phone": "+961 70 123 456"}).json()
    assert r["phone"] == "70123456" and r["last_used"] is None
    rid = r["id"]
    c.post(f"/api/admin/openrouter/codes/{rid}/name", headers=ADMIN, json={"student_name": "سارة"})                                  # the name alone leaves the number
    c.post(f"/api/admin/openrouter/codes/{rid}/name", headers=ADMIN, json={"student_name": "سارة", "phone": "٠٣ ١١٢ ٢٣٣"})
    s = c.post("/api/student/code/activate", json={"code": r["code"]}).json()["session"]
    sec = {"x-nabil-wallet-secret": "srv"}
    c.post("/api/wallet/hold", headers=sec, json={"session": s, "service": "ask", "op": "p"}); c.post("/api/wallet/settle", headers=sec, json={"session": s, "op": "p", "service": "ask", "ok": True, "real_cost": 0.01})
    row = [x for x in c.get("/api/admin/openrouter/codes", headers=ADMIN).json()["codes"] if x["id"] == rid][0]
    assert row["phone"] == "3112233" and row["last_used"] and row["percent_left"] < 100
    assert "phone" not in c.get("/api/wallet/balance", headers={"x-nabil-code-session": s}).json()


def test_internal_key_needs_the_server_secret(w):
    c, fake, _ = w
    _, s = phone(c)
    assert c.post("/api/internal/student/openrouter-key", headers={"x-nabil-code-session": s}).status_code == 403
    r = c.post("/api/internal/student/openrouter-key", headers={"x-nabil-code-session": s, "x-nabil-wallet-secret": "srv"}).json()
    assert r == {"key": list(fake.keys.values())[0]["key"], "provider": "openrouter"}
    assert c.post("/api/internal/student/openrouter-key", headers={"x-nabil-code-session": "x" * 30, "x-nabil-wallet-secret": "srv"}).status_code == 401


def test_live_nabil_second_model_on_the_same_key_never_the_free_one(w, monkeypatch):
    """The first model down: the second answers on the student's key. Both down: an error in Nabil's words, nothing taken, nothing free asked."""
    c, _, _ = w
    _, s = phone(c, "PREMIUM", 5.0)
    asked, up = [], {"google/gemini-3.6-flash"}

    async def one(model, system, msgs, key):
        asked.append((model, key))
        if model not in up:
            raise RuntimeError("openrouter chat 503")
        main.ai_meter.record(model, {"cost": 0.001}, on_key=True)
        yield "جواب نبيل"
    monkeypatch.setattr(main, "_stream_model", one)
    monkeypatch.setattr(main, "API_KEY", "free")
    monkeypatch.setattr(main.genai, "Client", lambda **k: object())             # any use of it would break the answer
    r = c.post("/api/chat/stream", json={"message": "شو هو الكسر؟"}, headers=H(s))
    assert r.status_code == 200 and "جواب نبيل" in r.text and len(asked) == 2 and len({k for _, k in asked}) == 1
    b = bal(c, s)
    assert b["spent_usd"] == pytest.approx(0.002)
    up.clear()
    r = c.post("/api/chat/stream", json={"message": "وشو هو الجذر؟"}, headers=H(s))
    assert '"error"' in r.text and "OpenRouter" not in r.text and "Gemini" not in r.text
    assert bal(c, s)["spent_usd"] == b["spent_usd"] and bal(c, s)["held_usd"] == 0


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

    async def fake_pcm(key, text, info=None):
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
    assert op.provider == "m:openrouter" and op.key_cost_usd > 0
    assert op.platform_usd == pytest.approx(op.price_usd - op.key_cost_usd) and op.price_usd == pytest.approx(2 * op.key_cost_usd, rel=1e-3)


def test_live_answer_streams_word_by_word_and_costs_twice(w, monkeypatch):
    c, _, _ = w
    _, s = phone(c)
    got = {}

    async def stream(system, msgs, key):
        got.update(system=system, key=key)
        for t in ("أولاً نجمع. ", "ثانياً نقسم. ", "الجواب 4."):
            yield t
        main.ai_meter.record("google/x", {"cost": 0.01}, on_key=True)
    monkeypatch.setattr(main, "openrouter_stream", stream)
    r = c.post("/api/chat/stream", json={"message": "كيف منحسب المعدل؟"}, headers=H(s))
    ev = [json.loads(x) for x in r.text.splitlines() if x.strip()]
    assert [e["type"] for e in ev] == ["delta", "delta", "delta", "done"] and got["key"].startswith("sk-") and "أولاً" in got["system"]
    assert bal(c, s)["spent_usd"] == pytest.approx(0.02)


def test_voice_is_corrected_to_openrouters_exact_cost(w, monkeypatch):
    """The sound's real cost comes a few seconds later: whatever the estimate was, the student ends at exactly 2 × it."""
    c, _, _ = w
    _, s = phone(c)

    async def pcm(key, t, info=None):
        info["gen"] = "gen-tts-1"
        return b"\0\0" * 2400

    async def cost(key, gen):
        assert key.startswith("sk-") and gen == "gen-tts-1"
        return 0.0123
    monkeypatch.setattr(main.lesson_audio, "openrouter_pcm", pcm); monkeypatch.setattr(main.lesson_audio, "mp3_of", lambda p: b"MP3")
    monkeypatch.setattr(wallet, "_generation_cost", cost)
    real = wallet._exact
    monkeypatch.setattr(wallet, "_exact", lambda h, p: real(h, p, waits=(0,)))
    with c:
        assert c.get("/api/tts", params={"t": "جملة الصوت الدقيقة " * 9, "v": "gemini"}, headers=H(s)).status_code == 200
        import time
        for _ in range(40):
            if bal(c, s)["spent_usd"] == pytest.approx(0.0246, abs=3e-6):
                break
            time.sleep(0.05)
        b = bal(c, s)
        assert b["spent_usd"] == pytest.approx(0.0246, abs=3e-6) and b["openrouter_usd"] == pytest.approx(0.0123, abs=3e-6)
        me = [x for x in c.get("/api/admin/wallet/report", headers=ADMIN).json()["codes"] if x["ratio"]]
        assert me and me[0]["ratio"] == 2.0 and me[0]["recorded_usd"] == pytest.approx(0.0123, abs=3e-6)


def test_an_expensive_preparation_is_still_twice_its_cost(w):
    """Dearer than the reservation: the price is 2 × the real cost all the same, not the reservation."""
    c, _, _ = w
    _, s = phone(c)
    sec = {"x-nabil-wallet-secret": main.os.environ["NABIL_WALLET_SECRET"]}
    r = c.post("/api/wallet/hold", headers=sec, json={"session": s, "service": "lesson_prep", "op": "dear", "approved": True})
    assert r.status_code == 200 and r.json()["held"] < 0.14
    r = c.post("/api/wallet/settle", headers=sec, json={"session": s, "op": "dear", "service": "lesson_prep", "ok": True, "real_cost": 0.07, "key_cost": 0.07})
    assert r.json()["charged"] == pytest.approx(0.14)


def test_a_code_made_by_hand_opens_everything(w):
    c = next(x for x in (w if isinstance(w, tuple) else (w,)) if hasattr(x, "post"))
    r = new(c, "ALL", 5.0)
    assert r.status_code == 200 and r.json()["package"] == "ALL"
    from openrouter_student_keys import PACKAGES
    assert {"ask", "voice", "exams", "images", "prep", "lessons"} <= set(PACKAGES["ALL"]["services"])
