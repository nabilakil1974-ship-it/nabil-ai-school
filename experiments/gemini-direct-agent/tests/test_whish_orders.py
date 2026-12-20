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
    assert op() == {"ask": [], "mail": [x]}
    c.post("/api/internal/whish/emailed", headers=S, json={"externalId": x, "ok": False, "error": "down"}); assert op()["mail"] == [x]
    c.post("/api/internal/whish/emailed", headers=S, json={"externalId": x, "ok": True}); assert op()["mail"] == []
    c.post(f"/api/admin/whish/orders/{x}/resend", headers=ADMIN); assert op()["mail"] == [x]
