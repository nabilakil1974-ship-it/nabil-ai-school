"""Accounts, daily quota, central spend cap, usage ledger: HTTP flow and concurrency (SQLite, fake students, fake Gemini)."""
import json
import os
import shutil
import tempfile
import threading
import types as pytypes
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from google.genai import types

import accounts
import auth_routes
import main

ADMIN = {"X-Nabil-Admin": "admin-secret"}


def answer_chunk(text, usage=None):
    kw = {"candidates": [types.Candidate(content=types.Content(role="model", parts=[types.Part(text=text)]))]}
    if usage:
        kw["usage_metadata"] = types.GenerateContentResponseUsageMetadata(prompt_token_count=usage[0], candidates_token_count=usage[1])
    return types.GenerateContentResponse(**kw)


class FakeModels:
    fail = False

    async def generate_content_stream(self, **kwargs):
        if FakeModels.fail:
            raise RuntimeError("provider down")

        async def chunks():
            yield answer_chunk("أهلاً، ")
            yield answer_chunk("هيدا الجواب.", usage=(4000, 700))
        return chunks()


FAKE_CLIENT = pytypes.SimpleNamespace(aio=pytypes.SimpleNamespace(models=FakeModels()))


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        pg = os.getenv("NABIL_TEST_DATABASE_URL")   # run the same tests on a real PostgreSQL when set
        if pg:
            from sqlalchemy import create_engine
            e = create_engine(pg.replace("postgresql://", "postgresql+psycopg://", 1))
            accounts.metadata.drop_all(e)
            e.dispose()
        self.store = accounts.Store(pg or "sqlite:///" + os.path.join(self.dir, "t.db"))
        auth_routes.use_store(self.store)
        self.patches = [patch.object(main, "API_KEY", "k"), patch.object(main.genai, "Client", lambda **kw: FAKE_CLIENT),
                        patch.object(main, "REQUIRE_LOGIN", True), patch.object(auth_routes, "ADMIN_TOKEN", "admin-secret"),
                        patch.object(auth_routes, "COOKIE_SECURE", False), patch.object(main.nabil_tools, "screen_context", self._no_screen)]
        for p in self.patches:
            p.start()
        FakeModels.fail = False

    async def _no_screen(self, room):
        return ""

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.store.engine.dispose()
        shutil.rmtree(self.dir, ignore_errors=True)

    def new_student(self, username="sara", quota=None):
        r = TestClient(main.app).post("/api/admin/students", headers=ADMIN, json={"username": username, "display_name": username, "grade": 9, "daily_quota": quota})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def logged_in(self, username="sara", quota=None):
        info = self.new_student(username, quota)
        c = TestClient(main.app)
        self.assertEqual(c.post("/api/auth/login", json={"username": username, "password": info["temporary_password"]}).status_code, 200)
        self.assertEqual(c.post("/api/auth/change-password", json={"old_password": info["temporary_password"], "new_password": "secret-123"}).status_code, 200)
        return c, info

    def ask(self, client, rid, message="اشرحلي الكسور"):
        r = client.post("/api/chat/stream", json={"message": message, "request_id": rid})
        events = [json.loads(line) for line in r.text.splitlines() if line.strip()] if r.status_code == 200 else []
        return r, events


class AccountFlowTest(Base):
    def test_admin_token_required(self):
        r = TestClient(main.app).post("/api/admin/students", json={"username": "sara"})
        self.assertEqual(r.status_code, 403)

    def test_login_password_change_and_question(self):
        info = self.new_student("sara")
        self.assertTrue(info["student_id"].startswith("NB-"))
        c = TestClient(main.app)
        self.assertEqual(c.post("/api/chat/stream", json={"message": "x"}).status_code, 401)           # not logged in
        self.assertEqual(c.post("/api/auth/login", json={"username": "sara", "password": "wrong"}).status_code, 401)
        r = c.post("/api/auth/login", json={"username": "SARA ", "password": info["temporary_password"]})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["must_change_password"])
        cookie = r.headers["set-cookie"].lower()
        self.assertIn("httponly", cookie)
        self.assertNotIn(info["temporary_password"].lower(), cookie)                                   # only a random token
        self.assertEqual(self.ask(c, "q0")[0].status_code, 403)                                        # temp password must change first
        self.assertEqual(c.post("/api/auth/change-password", json={"old_password": info["temporary_password"], "new_password": "secret-123"}).status_code, 200)
        r, events = self.ask(c, "q1")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(events[0]["type"], "quota")
        self.assertEqual(events[0]["used"], 1)
        self.assertEqual(events[-1]["type"], "done")
        me = c.get("/api/me").json()
        self.assertEqual(me["quota"]["used"], 1)
        self.assertEqual(me["quota"]["remaining"], accounts.DEFAULT_DAILY_QUOTA - 1)

    def test_ledger_uses_real_tokens_and_free_mode_costs_nothing(self):
        c, info = self.logged_in()
        self.ask(c, "q1")
        with self.store.engine.connect() as conn:
            row = conn.execute(accounts.select(accounts.usage_ledger)).mappings().one()
        self.assertEqual((row["status"], row["input_tokens"], row["output_tokens"]), ("settled", 4000, 700))
        self.assertAlmostEqual(row["estimated_usd"], accounts.cost_usd(main.MODEL, 4000, 700))
        self.assertGreater(row["estimated_usd"], 0)
        self.assertEqual(row["actual_usd"], 0.0)                                                       # free tier: nothing was paid
        rep = TestClient(main.app).get("/api/admin/report", headers=ADMIN).json()
        self.assertEqual(rep["actual_usd_total"], 0.0)
        self.assertGreater(rep["estimated_usd_total"], 0)
        self.assertEqual(rep["budget"]["actual_usd"], 0.0)

    def test_same_request_id_charged_once(self):
        c, _ = self.logged_in()
        self.assertEqual(self.ask(c, "same")[0].status_code, 200)
        r, _ = self.ask(c, "same")
        self.assertEqual(r.status_code, 409)
        self.assertEqual(c.get("/api/me").json()["quota"]["used"], 1)

    def test_quota_exhaustion_and_top_up(self):
        c, info = self.logged_in(quota=2)
        self.assertEqual(self.ask(c, "a")[0].status_code, 200)
        self.assertEqual(self.ask(c, "b")[0].status_code, 200)
        r, _ = self.ask(c, "c")
        self.assertEqual(r.status_code, 429)
        self.assertEqual(r.json()["detail"]["kind"], "quota")
        self.assertEqual(c.get("/api/me").json()["quota"]["warning"], "empty")
        self.assertEqual(TestClient(main.app).post(f"/api/admin/students/{info['student_id']}/top-up", headers=ADMIN, json={"extra_questions": 1}).status_code, 200)
        self.assertEqual(self.ask(c, "d")[0].status_code, 200)
        self.assertEqual(self.ask(c, "e")[0].status_code, 429)

    def test_failed_answer_gives_the_question_back(self):
        c, _ = self.logged_in(quota=1)
        FakeModels.fail = True
        r, events = self.ask(c, "f1")
        self.assertEqual(events[-1]["type"], "error")
        self.assertEqual(c.get("/api/me").json()["quota"]["used"], 0)
        with self.store.engine.connect() as conn:
            self.assertEqual(conn.execute(accounts.select(accounts.usage_ledger.c.status)).scalar(), "failed")
        FakeModels.fail = False
        self.assertEqual(self.ask(c, "f2")[0].status_code, 200)

    def test_two_devices_same_balance_and_two_students_one_device(self):
        c1, info = self.logged_in("sara", quota=5)
        c2 = TestClient(main.app)                                                                       # Sara's second phone
        c2.post("/api/auth/login", json={"username": "sara", "password": "secret-123"})
        self.ask(c1, "p1")
        self.ask(c2, "p2")
        self.assertEqual(c1.get("/api/me").json()["quota"]["used"], 2)
        self.assertEqual(c2.get("/api/me").json()["quota"]["used"], 2)
        # Ali logs in on Sara's phone: his own balance
        ali = self.new_student("ali", quota=5)
        c2.post("/api/auth/logout")
        c2.post("/api/auth/login", json={"username": "ali", "password": ali["temporary_password"]})
        self.assertEqual(c2.get("/api/me").json()["quota"]["used"], 0)
        self.assertEqual(c1.get("/api/me").json()["quota"]["used"], 2)

    def test_lockout_and_admin_reset_logs_out_everywhere(self):
        c, info = self.logged_in()
        other = TestClient(main.app)
        for _ in range(accounts.MAX_FAILED_LOGINS):
            other.post("/api/auth/login", json={"username": "sara", "password": "bad"})
        self.assertEqual(other.post("/api/auth/login", json={"username": "sara", "password": "secret-123"}).status_code, 429)
        temp = TestClient(main.app).post(f"/api/admin/students/{info['student_id']}/reset-password", headers=ADMIN).json()["temporary_password"]
        self.assertEqual(c.get("/api/me").status_code, 401)                                            # old session gone
        r = other.post("/api/auth/login", json={"username": "sara", "password": temp})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["must_change_password"])

    def test_disabled_student_cannot_ask(self):
        c, info = self.logged_in()
        TestClient(main.app).post(f"/api/admin/students/{info['student_id']}/status", headers=ADMIN, json={"status": "disabled"})
        self.assertEqual(self.ask(c, "z")[0].status_code, 401)


class PermanentDatabaseTest(unittest.TestCase):
    def test_no_start_without_a_permanent_database(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DATABASE_URL", None)
            os.environ.pop("NABIL_ALLOW_SQLITE", None)
            with self.assertRaises(RuntimeError):
                accounts.Store()

    def test_app_refuses_to_start_without_database(self):
        os.environ.pop("DATABASE_URL", None)
        os.environ.pop("NABIL_ALLOW_SQLITE", None)
        old = auth_routes._store
        auth_routes._store = None
        try:
            with patch.object(main, "REQUIRE_LOGIN", True), self.assertRaises(RuntimeError):
                with TestClient(main.app):
                    pass
        finally:
            auth_routes._store = old

    def test_postgres_urls_use_psycopg(self):
        captured = {}
        with patch.object(accounts, "create_engine", lambda url, **kw: captured.setdefault("url", url) and (_ for _ in ()).throw(SystemExit)):
            for given in ("postgres://u:p@h/db", "postgresql://u:p@h/db"):
                captured.clear()
                with self.assertRaises(SystemExit):
                    accounts.Store(given)
                self.assertEqual(captured["url"], "postgresql+psycopg://u:p@h/db")


class ConcurrencyTest(Base):
    def test_parallel_questions_never_exceed_the_daily_quota(self):
        info = self.store.create_student("race", password="pw-123456", daily_quota=5)
        student = self.store.student_for_token(self.store.login("race", "pw-123456")["token"])
        results = []

        def go(i):
            try:
                self.store.reserve(student, f"r{i}", main.MODEL, 0.01)
                results.append("ok")
            except accounts.QuotaError as exc:
                results.append(exc.kind)
        threads = [threading.Thread(target=go, args=(i,)) for i in range(40)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(results.count("ok"), 5, results)
        self.assertEqual(self.store.quota_status(student)["used"], 5)

    def test_parallel_paid_questions_never_exceed_the_spend_cap(self):
        with patch.object(accounts, "BILLING_MODE", "paid"), patch.object(accounts, "SPEND_CAP_USD", 0.10):
            studs = []
            for i in range(10):
                self.store.create_student(f"stu{i}", password="pw-123456", daily_quota=100)
                studs.append(self.store.student_for_token(self.store.login(f"stu{i}", "pw-123456")["token"]))
            results = []

            def go(i):
                try:
                    self.store.reserve(studs[i % 10], f"b{i}", main.MODEL, 0.03)     # 0.03 $ worst case each
                    results.append("ok")
                except accounts.QuotaError as exc:
                    results.append(exc.kind)
            threads = [threading.Thread(target=go, args=(i,)) for i in range(50)]
            [t.start() for t in threads]
            [t.join() for t in threads]
            self.assertEqual(results.count("ok"), 3, results)                              # 3 × 0.03 ≤ 0.10 < 4 × 0.03
            self.assertEqual(results.count("budget"), 47)
            b = self.store.budget_status()
            self.assertLessEqual(b["reserved_usd"] + b["actual_usd"], 0.10 + 1e-9)
            # settling with the real (smaller) cost frees room for more questions
            with self.store.engine.connect() as conn:
                reserved_ids = [row[0] for row in conn.execute(accounts.select(accounts.usage_ledger.c.request_id).where(accounts.usage_ledger.c.status == "reserved"))]
            for rid in reserved_ids:
                self.store.settle(rid, 4000, 700)
            b = self.store.budget_status()
            self.assertAlmostEqual(b["reserved_usd"], 0.0, places=9)
            self.assertAlmostEqual(b["actual_usd"], 3 * accounts.cost_usd(main.MODEL, 4000, 700), places=9)
            self.assertEqual(b["actual_usd"], b["estimated_usd"])                         # paid: actual = estimated
            self.store.reserve(studs[0], "after", main.MODEL, 0.03)                       # room again after settling

    def test_cap_never_above_30_dollars(self):
        self.assertLessEqual(accounts.SPEND_CAP_USD, 30.0)
        with patch.dict(os.environ, {"NABIL_SPEND_CAP_USD": "500"}):
            import importlib
            fresh = importlib.reload(accounts)
            try:
                self.assertEqual(fresh.SPEND_CAP_USD, 30.0)
            finally:
                os.environ.pop("NABIL_SPEND_CAP_USD", None)
                importlib.reload(accounts)


if __name__ == "__main__":
    unittest.main()
