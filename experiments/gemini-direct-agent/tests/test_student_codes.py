"""Codes ↔ per-student OpenRouter keys, against a fake OpenRouter (no money, no network)."""
import asyncio, json, os, tempfile
import httpx, pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

os.environ.setdefault("NABIL_ADMIN_TOKEN", "adm")
import accounts, auth_routes, main, openrouter_student_keys as K

ADMIN = {"x-nabil-admin": auth_routes.ADMIN_TOKEN or "adm"}


class FakeOR:
    def __init__(self):
        self.keys, self.calls, self.fail_next, self.usage = {}, [], None, {}

    async def __call__(self, method, path, key, payload=None):
        self.calls.append((method, path, key, payload))
        req = httpx.Request(method, "https://x")
        if self.fail_next:
            f, self.fail_next = self.fail_next, None
            if f == "timeout":
                n = len(self.keys) + 1
                self.keys[f"h{n}"] = {"name": payload["name"], "limit": payload["limit"], "key": f"sk-{n}", "disabled": False}
                raise httpx.ReadTimeout("lost", request=req)
            return httpx.Response(f, json={}, request=req)
        if method == "POST" and path == "/keys":
            n = len(self.keys) + 1
            self.keys[f"h{n}"] = {"name": payload["name"], "limit": payload["limit"], "key": f"sk-{n}", "disabled": False}
            return httpx.Response(201, json={"key": f"sk-{n}", "data": {"hash": f"h{n}", "name": payload["name"], "limit": payload["limit"], "limit_reset": None}}, request=req)
        if method == "GET" and path == "/keys":
            return httpx.Response(200, json={"data": [{"hash": h, "name": k["name"]} for h, k in self.keys.items()]}, request=req)
        if method == "PATCH":
            self.keys[path.split("/")[-1]]["disabled"] = True
            return httpx.Response(200, json={}, request=req)
        if method == "GET" and path == "/key":
            return httpx.Response(200, json={"data": {"usage": self.usage.get(key, 0.0)}}, request=req)
        if path == "/chat/completions":
            k = [v for v in self.keys.values() if v["key"] == key][0]
            if k["disabled"] or self.usage.get(key, 0) >= k["limit"]:
                return httpx.Response(402, json={}, request=req)
            self.usage[key] = self.usage.get(key, 0) + 0.5
            return httpx.Response(200, json={"choices": [{"message": {"content": "جواب"}}]}, request=req)
        return httpx.Response(404, request=req)


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("NABIL_SECRET_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("OPENROUTER_MANAGEMENT_KEY", "mgmt")
    monkeypatch.setattr(auth_routes, "ADMIN_TOKEN", ADMIN["x-nabil-admin"])
    store = accounts.Store("sqlite:///" + tempfile.mktemp(suffix=".db"))
    auth_routes.use_store(store)
    fake = FakeOR()
    monkeypatch.setattr(K, "_openrouter", fake)
    return TestClient(main.app), fake, store


def new(c, pkg="PRO", amount=1.0, rid=None):
    import uuid
    return c.post("/api/admin/openrouter/codes", headers=ADMIN, json={"package": pkg, "amount": amount, "request_id": rid or uuid.uuid4().hex})


def test_each_click_new_key_and_code_bound(env):
    c, fake, _ = env
    a, b, d = new(c, "PLUS", 5).json(), new(c, "PRO", 12).json(), new(c, "PREMIUM", 20).json()
    assert len({a["code"], b["code"], d["code"]}) == 3 and len(fake.keys) == 3
    assert [k["limit"] for k in fake.keys.values()] == [5, 12, 20]
    assert all(x["status"] == "new" for x in (a, b, d))
    assert "sk-" not in json.dumps(c.get("/api/admin/openrouter/codes", headers=ADMIN).json())       # the secret never leaves


def test_same_click_twice_one_key(env):
    c, fake, _ = env
    x, y = new(c, rid="same-request-1").json(), new(c, rid="same-request-1").json()
    assert x["code"] == y["code"] and len(fake.keys) == 1


def test_lost_connection_key_switched_off_no_code(env):
    c, fake, _ = env
    fake.fail_next = "timeout"
    assert new(c).status_code == 502
    assert list(fake.keys.values())[0]["disabled"] is True                                         # never a live key without its code
    assert c.get("/api/admin/openrouter/codes", headers=ADMIN).json()["codes"] == []


def test_busy_openrouter_says_try_in_10_minutes(env):
    c, fake, _ = env
    fake.fail_next = 429
    r = new(c)
    assert r.status_code == 429 and "10 دقايق" in r.json()["detail"]


def test_one_code_several_phones_one_balance(env):
    c, fake, _ = env
    code = new(c, "PRO", 1.0).json()["code"]
    s = c.post("/api/student/code/activate", json={"code": code.lower().replace("-", " ")}).json()["session"]
    s2 = c.post("/api/student/code/activate", json={"code": code}).json()["session"]                  # a second phone: allowed
    assert s2 != s
    h = {"x-nabil-code-session": s}
    assert c.get("/api/student/code/balance", headers=h).json()["percent_left"] == 100
    r = c.post("/api/student/code/ask", headers=h, json={"question": "شو هي الكسور؟"}).json()
    assert r["answer"] == "جواب" and r["percent_left"] == 50
    assert c.get("/api/student/code/balance", headers={"x-nabil-code-session": s2}).json()["percent_left"] == 50   # same balance
    c.post("/api/student/code/ask", headers={"x-nabil-code-session": s2}, json={"question": "كمان"})
    r = c.post("/api/student/code/ask", headers=h, json={"question": "كمان"})
    assert r.status_code == 402 and "كود جديد" in r.json()["detail"]["message"]  and "70114995" in r.json()["detail"]["message"]                               # spent up: stops, no other key


def test_students_never_share_keys(env):
    c, fake, _ = env
    s1 = c.post("/api/student/code/activate", json={"code": new(c, "PRO", 1).json()["code"]}).json()["session"]
    s2 = c.post("/api/student/code/activate", json={"code": new(c, "PRO", 1).json()["code"]}).json()["session"]
    c.post("/api/student/code/ask", headers={"x-nabil-code-session": s1}, json={"question": "a"})
    c.post("/api/student/code/ask", headers={"x-nabil-code-session": s2}, json={"question": "b"})
    used = [k for m, p, k, _ in fake.calls if p == "/chat/completions"]
    assert used == ["sk-1", "sk-2"]
    assert c.get("/api/student/code/balance", headers={"x-nabil-code-session": "made-up"}).status_code == 401


def test_package_opens_only_its_services(env):
    c, _, _ = env
    s = c.post("/api/student/code/activate", json={"code": new(c, "PLUS", 5).json()["code"]}).json()["session"]
    r = c.post("/api/student/code/ask", headers={"x-nabil-code-session": s}, json={"question": "a"})
    assert r.status_code == 403 and "NABIL PLUS" in r.json()["detail"]
    assert "ask" not in c.get("/api/student/code/balance", headers={"x-nabil-code-session": s}).json()["services"]


def test_revoke_and_unbind(env):
    c, fake, _ = env
    row = new(c).json()
    s = c.post("/api/student/code/activate", json={"code": row["code"]}).json()["session"]
    assert c.post(f"/api/admin/openrouter/codes/{row['id']}/unbind", headers=ADMIN).status_code == 200
    assert c.get("/api/student/code/balance", headers={"x-nabil-code-session": s}).status_code == 401   # old phone out
    s2 = c.post("/api/student/code/activate", json={"code": row["code"]}).json()["session"]             # new phone in
    assert c.post(f"/api/admin/openrouter/codes/{row['id']}/revoke", headers=ADMIN).status_code == 200
    assert fake.keys["h1"]["disabled"] and c.get("/api/student/code/balance", headers={"x-nabil-code-session": s2}).status_code == 401


def test_ali_kept_and_admin_only(env):
    c, fake, store = env
    assert c.post("/api/admin/openrouter/codes", json={"package": "PRO", "amount": 1, "request_id": "xxxxxxxx1"}).status_code == 403
    assert c.post("/api/admin/openrouter/keys/ali", headers=ADMIN).status_code == 200
    new(c)
    with store.engine.connect() as conn:
        assert [r.name for r in conn.execute(K.select(K._keys))] == ["Ali"]
    assert c.post("/api/admin/openrouter/keys/ali", headers=ADMIN).status_code == 409


def test_pages_served(env):
    c, _, _ = env
    assert "فعّل اشتراكك" in c.get("/code").text and "70114995" in c.get("/code").text
    assert "إنشاء مفتاح وكود جديد" in c.get("/static/openrouter-admin.html").text


def test_platform_may_check_codes_cross_site(env):
    c, _, _ = env
    r = c.options("/api/student/code/activate", headers={"Origin": "https://nabil-ai-tutor-preview.onrender.com",
                                                         "Access-Control-Request-Method": "POST"})
    assert r.headers.get("access-control-allow-origin") == "https://nabil-ai-tutor-preview.onrender.com"
