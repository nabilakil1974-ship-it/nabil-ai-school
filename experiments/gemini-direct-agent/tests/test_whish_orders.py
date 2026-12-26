"""Whish orders → codes, against the fake OpenRouter (no money, no network)."""
import hashlib, itertools
import pytest
from test_student_codes import ADMIN, env  # noqa: F401
import openrouter_student_keys as K, whish_orders as W

S, N, TH = {"x-nabil-wallet-secret": "srv"}, itertools.count(100000000000000001), hashlib.sha256(b"tok").hexdigest()


@pytest.fixture
def w(env, monkeypatch):
    monkeypatch.setenv("NABIL_WALLET", "on"); monkeypatch.setenv("NABIL_WALLET_SECRET", "srv")
    return env


def order(c, sandbox=False, **k):
    x = str(next(N))
    r = c.post("/api/internal/whish/orders", headers=S, json={"externalId": x, "tokenHash": TH, "phone": "03 123 456", "email": "s@example.com", "amount": 7.5, "sandbox": sandbox, **k})
    return x if r.status_code == 200 else r.status_code


def settle(c, x, phone="0096103123456", sandbox=False, status="success", **k):
    return c.post("/api/internal/whish/settle", headers=S, json={"externalId": x, "status": status, "payerPhone": phone, "sandbox": sandbox, **k})


def test_phones_compared_whatever_the_format():
    assert {W.phone_key(p) for p in ("70114995", "+961 70 114 995", "0096170114995", "٧٠١١٤٩٩٥", "96170114995")} == {"70114995"}
    assert W.phone_key("03123456") == W.phone_key("9613123456") == "3123456" and W.phone_key("70114996") != "70114995"


def test_paid_by_the_same_phone_makes_one_code_with_the_paid_amount(w):
    c, fake, _ = w
    x = order(c)
    r = settle(c, x).json()
    assert r["status"] == "issued" and r["code"].startswith("NBL-")
    assert [k["limit"] for k in fake.keys.values()] == [7.5]
    assert settle(c, x).json()["code"] == r["code"] and len(fake.keys) == 1                      # the notice twice: still one code
    s = c.post("/api/student/code/activate", json={"code": r["code"]}).json()["session"]
    b = c.get("/api/student/code/balance", headers={"x-nabil-code-session": s}).json()
    assert b["percent_left"] == 100 and {"ask", "prep", "exams", "live"} <= set(b["services"])
    own = lambda t: c.post("/api/internal/whish/order", headers=S, json={"externalId": x, "tokenHash": t}).json()["owner"]
    assert own(TH) and not own("0" * 64) and not own("")


def test_other_phone_no_phone_or_other_amount_wait_for_him(w):
    c, fake, _ = w
    a, b, d = order(c), order(c), order(c)
    assert settle(c, a, "70999999").json()["status"] == settle(c, b, "").json()["status"] == settle(c, d, amount=1).json()["status"] == "review"
    assert not fake.keys and settle(c, a).json()["status"] == "review"                          # a later notice does not overrule him
    assert c.post(f"/api/admin/whish/orders/{a}/approve").status_code == 403
    assert c.post(f"/api/admin/whish/orders/{a}/approve", headers=ADMIN).json()["code"].startswith("NBL-")
    assert c.post(f"/api/admin/whish/orders/{a}/approve", headers=ADMIN).status_code == 409 and len(fake.keys) == 1
    assert c.post(f"/api/admin/whish/orders/{b}/reject", headers=ADMIN).json()["status"] == "rejected" and settle(c, b).json()["status"] == "rejected"
    d = c.get("/api/admin/whish/orders", headers=ADMIN).json()
    assert d["paid"] == 3 and d["review"] == 1


def test_sandbox_money_never_makes_a_real_code(w):
    c, fake, _ = w
    x = order(c, sandbox=True)
    assert settle(c, x).status_code == 409                                                       # created in test, settled as real: refused
    r = settle(c, x, sandbox=True).json()
    assert r["status"] == "issued" and r["code"] == W.TEST_CODE and not fake.keys
    assert c.post("/api/student/code/activate", json={"code": W.TEST_CODE}).status_code == 400
    assert c.get("/api/admin/whish/orders", headers=ADMIN).json()["total"] == 0


def test_openrouter_down_the_paid_order_is_finished_later(w):
    c, fake, _ = w
    x = order(c)
    fake.fail_next = 500
    assert settle(c, x).status_code == 502
    assert x in c.post("/api/internal/whish/open", headers=S).json()["ask"]
    assert settle(c, x).json()["status"] == "issued" and len(fake.keys) == 1
    y = order(c); fake.fail_next = "timeout"                                                     # a key was made but the answer was lost
    assert settle(c, y).status_code == 502 and settle(c, y).json()["status"] == "issued"
    assert [k["disabled"] for k in fake.keys.values()] == [False, True, False]


def test_failed_then_paid_limits_secret_and_mail(w):
    c, _, _ = w
    x = order(c)
    assert settle(c, x, status="failed").json()["status"] == "failed" and settle(c, x).json()["status"] == "issued"
    assert settle(c, x, status="failed").json()["status"] == "issued"
    assert order(c, amount=4.99) == 422 and order(c, amount=501) == 422 and order(c, email="x") == 422 and order(c, phone="123456") == 400
    assert c.post("/api/internal/whish/open").status_code == 403 and c.get("/api/admin/whish/orders").status_code == 403
    op = lambda: c.post("/api/internal/whish/open", headers=S).json()
    assert op() == {"ask": [], "mail": [x], "tell": []}
    c.post("/api/internal/whish/emailed", headers=S, json={"externalId": x, "ok": False, "error": "down"}); assert op()["mail"] == [x]
    c.post("/api/internal/whish/emailed", headers=S, json={"externalId": x, "ok": True}); assert op()["mail"] == []
    c.post(f"/api/admin/whish/orders/{x}/resend", headers=ADMIN); assert op()["mail"] == [x]


def test_teacher_link_discount_share_renewals_and_his_own_payment(w):
    c, fake, _ = w
    assert c.post("/api/admin/whish/teachers", json={"name": "أحمد", "phone": "71 222 333"}).status_code == 403
    assert c.post("/api/admin/whish/teachers", headers=ADMIN, json={"name": "أحمد", "phone": "71 222 333", "ref": "ahmad"}).json()["ref"] == "ahmad"
    assert c.post("/api/admin/whish/teachers", headers=ADMIN, json={"name": "سامي", "phone": "71 222 334", "ref": "ahmad"}).status_code == 409
    assert c.post("/api/admin/whish/teachers", headers=ADMIN, json={"name": "سامي", "phone": "71 222 334", "ref": "A b"}).status_code == 400
    info = lambda **k: c.post("/api/internal/whish/ref", headers=S, json={"ref": "ahmad", **k}).json()
    assert info(visit=True)["name"] == "أحمد" and info()["discount"] == 5 and c.post("/api/internal/whish/ref", headers=S, json={"ref": "nobody"}).json()["active"] is False
    mk = lambda **k: c.post("/api/internal/whish/orders", headers=S, json={"externalId": str(next(N)), "tokenHash": TH, "phone": "03 123 456", "email": "s@example.com", "amount": 10, "sandbox": False, **k})
    a = mk(ref="ahmad"); assert a.json()["price"] == 9.5 and a.json()["teacher"] == "أحمد"
    xa = c.get("/api/admin/whish/orders", headers=ADMIN).json()["orders"][0]["externalId"]
    assert settle(c, xa, amount=10).json()["status"] == "review"                                 # Whish took the full amount: not this order's price
    assert c.post(f"/api/admin/whish/orders/{xa}/approve", headers=ADMIN).json()["status"] == "issued"
    assert [k["limit"] for k in fake.keys.values()] == [10]                                     # the code is worth the full 10 $
    r = mk(); assert r.json()["price"] == 9.5                                                    # renewal without the link: still his student
    xr = c.get("/api/admin/whish/orders", headers=ADMIN).json()["orders"][0]["externalId"]
    assert settle(c, xr, amount=9.5).json()["status"] == "issued"
    o = mk(ref="ahmad", phone="71222333"); assert o.json()["price"] == 9.5                       # the teacher himself: discount only
    xo = c.get("/api/admin/whish/orders", headers=ADMIN).json()["orders"][0]["externalId"]
    assert settle(c, xo, "71222333", amount=9.5).json()["status"] == "issued"
    assert mk(phone="76 555 666").json()["price"] == 10                                          # another student, no link: full price
    t = c.get("/api/admin/whish/teachers", headers=ADMIN).json()["teachers"][0]
    assert (t["visits"], t["students"], t["payments"], t["renewals"], t["total"], t["earned"], t["own"]) == (1, 1, 2, 1, 19.0, 0.95, 1)
    assert c.post("/api/admin/whish/teachers/ahmad/payout", headers=ADMIN, json={"amount": 0.5}).json()["ok"]
    page = lambda k: c.post("/api/internal/whish/teacher", headers=S, json={"ref": "ahmad", "key": k})
    p = page(t["key"]).json()
    assert p["due"] == 0.45 and p["paidOut"] == 0.5 and "phone" not in p and "key" not in p and "71222333" not in str(p) and "3123456" not in str(p)
    assert page("wrong").status_code == 404 and page("").status_code == 404
    j = c.post("/api/internal/whish/join", headers=S, json={"name": "منى خليل", "phone": "76 111 222", "school": "ثانوية صور"}).json()
    assert j["ref"].startswith("t") and len(j["key"]) > 15 and j["name"] == "منى خليل — ثانوية صور"
    assert c.post("/api/internal/whish/join", headers=S, json={"name": "منى", "phone": "0096176111222"}).status_code == 409     # one link per Whish number
    assert c.post("/api/internal/whish/join", json={"name": "منى", "phone": "76111223"}).status_code == 403
    assert page("x").status_code == 404 and c.post("/api/internal/whish/teacher", headers=S, json={"ref": j["ref"], "key": j["key"]}).json()["payments"] == 0
    assert c.post("/api/internal/whish/open", headers=S).json()["tell"] == []                                   # 0.45 $ due: not yet 20 $
    for _ in range(4):                                                                                          # 4 × 100 $ from his student: 19 $ + 0.45
        mk(amount=100); x = c.get("/api/admin/whish/orders", headers=ADMIN).json()["orders"][0]["externalId"]; settle(c, x, amount=95)
    assert c.post("/api/internal/whish/open", headers=S).json()["tell"] == []
    tl = c.post("/api/internal/whish/tell", headers=S, json={"ref": "ahmad"}).json(); assert (tl["due"], tl["phone"], tl["ready"]) == (19.45, "71222333", False)
    mk(amount=50); x = c.get("/api/admin/whish/orders", headers=ADMIN).json()["orders"][0]["externalId"]; settle(c, x, amount=47.5)
    assert c.post("/api/internal/whish/tell", headers=S, json={"ref": "ahmad"}).json()["ready"] is True
    assert c.post("/api/internal/whish/open", headers=S).json()["tell"] == ["ahmad"]
    c.post("/api/internal/whish/tell", headers=S, json={"ref": "ahmad", "done": True}); assert c.post("/api/internal/whish/open", headers=S).json()["tell"] == []
    c.post("/api/admin/whish/teachers/ahmad/payout", headers=ADMIN, json={"amount": 21.83}); assert c.post("/api/internal/whish/teacher", headers=S, json={"ref": "ahmad", "key": t["key"]}).json()["due"] == 0
    assert c.post("/api/admin/whish/teachers/ahmad/stop", headers=ADMIN).json()["ok"] and mk(ref="ahmad").json()["price"] == 10
    assert c.get("/api/admin/whish/orders", headers=ADMIN).json()["total"] == 28.5 + 380 + 47.5   # what was really paid
