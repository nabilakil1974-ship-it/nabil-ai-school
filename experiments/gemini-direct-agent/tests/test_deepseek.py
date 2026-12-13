"""DeepSeek backup: off without a key, hard 5 $ cap (never raised by settings), atomic reservations, refunds on failure,
and the chat answers from the backup when Gemini refuses."""
import asyncio, functools, json, os, tempfile, threading, unittest
os.environ.setdefault("NABIL_ALLOW_SQLITE", "1")
import httpx
import accounts, deepseek


def transport(ok=True, tin=1000, tout=500, text="جواب احتياطي."):
    def handler(req):
        assert req.headers["authorization"].startswith("Bearer ")
        body = json.loads(req.content)
        assert body["model"] == "deepseek-flash" and "tools" not in body, "text only, no tools"
        if not ok:
            return httpx.Response(500, json={"error": "down"})
        return httpx.Response(200, json={"choices": [{"message": {"content": text}}], "usage": {"prompt_tokens": tin, "completion_tokens": tout}})
    return httpx.MockTransport(handler)


class DeepSeekTest(unittest.TestCase):
    def setUp(self):
        self.store = accounts.Store("sqlite:///" + tempfile.mktemp(suffix=".db"))
        self.b = deepseek.Budget(self.store)
        os.environ["DEEPSEEK_API_KEY"] = "sk-test"
        self.cap = deepseek.CAP_USD

    def tearDown(self):
        deepseek.CAP_USD = self.cap
        os.environ.pop("DEEPSEEK_API_KEY", None)

    def test_cap_never_above_5(self):
        for v, want in (("50", 5.0), ("3", 3.0), ("0", 0.0), ("abc", 0.0)):
            os.environ["NABIL_DEEPSEEK_CAP_USD"] = v
            self.assertEqual(deepseek.configured_cap(), want)
        os.environ.pop("NABIL_DEEPSEEK_CAP_USD")
        self.assertEqual(deepseek.configured_cap(), 5.0)

    def test_off_without_key(self):
        os.environ.pop("DEEPSEEK_API_KEY")
        self.assertFalse(deepseek.enabled())
        with self.assertRaises(deepseek.BackupUnavailable):
            asyncio.run(deepseek.complete(self.b, "s", [{"role": "user", "content": "q"}], transport=transport()))

    def test_real_cost_recorded_and_failure_refunded(self):
        text, tin, tout = asyncio.run(deepseek.complete(self.b, "s", [{"role": "user", "content": "q"}], transport=transport()))
        self.assertEqual(text, "جواب احتياطي.")
        st = self.b.status()
        self.assertAlmostEqual(st["spent_usd"], round(deepseek.cost(1000, 500), 4), places=4)
        with self.assertRaises(httpx.HTTPStatusError):
            asyncio.run(deepseek.complete(self.b, "s", [{"role": "user", "content": "q"}], transport=transport(ok=False)))
        st2 = self.b.status()
        self.assertEqual(st2["calls"], 1, "a failed call is not counted")
        self.assertAlmostEqual(st2["remaining_usd"], round(deepseek.CAP_USD - st["spent_usd"], 4), places=3)

    def test_stops_by_itself_at_the_cap(self):
        deepseek.CAP_USD = 0.01
        done = 0
        for _ in range(50):
            try:
                asyncio.run(deepseek.complete(self.b, "s", [{"role": "user", "content": "q"}], max_tokens=1400, transport=transport(tout=1400)))
                done += 1
            except deepseek.BackupUnavailable:
                break
        self.assertGreater(done, 0)
        self.assertLessEqual(self.b.status()["spent_usd"], 0.01)

    def test_parallel_reservations_respect_cap(self):
        deepseek.CAP_USD = 0.05
        ok = []
        def take():
            ok.append(self.b.reserve(0.004))
        ts = [threading.Thread(target=take) for _ in range(40)]
        [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual(sum(ok), 12, "0.05 / 0.004 = 12 reservations at most")

    def test_chat_answers_from_backup_when_gemini_fails(self):
        os.environ["DATABASE_URL"] = "sqlite:///" + tempfile.mktemp(suffix=".db")
        import main, auth_routes
        from fastapi.testclient import TestClient
        auth_routes._store = None          # a fresh database for this test
        main.REQUIRE_LOGIN, main.API_KEY = False, "fake"
        class Boom:
            def __init__(self, **kw): self.aio = type("A", (), {"models": self})()
            async def generate_content_stream(self, **kw): raise RuntimeError("429 RESOURCE_EXHAUSTED")
        old_client, old_complete = main.genai.Client, deepseek.complete
        async def no_screen(room): return ""
        main.nabil_tools.screen_context = no_screen
        main.genai.Client = Boom
        deepseek.complete = functools.partial(old_complete, transport=transport(text="الحمض الكربوكسيلي فيه COOH."))
        try:
            with TestClient(main.app) as c:
                r = c.post("/api/chat/stream", json={"message": "شو هو الحمض الكربوكسيلي؟"})
                events = [json.loads(l) for l in r.text.splitlines() if l.strip()]
        finally:
            main.genai.Client, deepseek.complete = old_client, old_complete
        kinds = [e["type"] for e in events]
        self.assertIn("delta", kinds); self.assertEqual(kinds[-1], "done")
        self.assertIn("COOH", "".join(e.get("text", "") for e in events if e["type"] == "delta"))


if __name__ == "__main__":
    unittest.main()
