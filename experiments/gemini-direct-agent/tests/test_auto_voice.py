"""The lessons are voiced by themselves every day: the loop goes on from where it stopped, waits after Google's daily limit
until the next reset, and stops when everything is done."""
import asyncio, os, sys, tempfile, time
os.environ["NABIL_ALLOW_SQLITE"] = "1"; os.environ["DATABASE_URL"] = "sqlite:///" + tempfile.mktemp(suffix=".db")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import main


def test_next_reset_is_morning_in_beirut():
    t = time.mktime((2026, 12, 14, 15, 0, 0, 0, 0, 0)) - time.timezone   # 15:00 UTC
    r = time.gmtime(main._next_reset(t))
    assert (r.tm_mday, r.tm_hour, r.tm_min) == (15, 8, 5)                # next day 08:05 UTC = 10:05 Beirut


def test_loop_runs_once_per_wake_and_respects_the_limit(monkeypatch):
    calls = []
    class LA:
        jobs = {}
        async def generate_many(self, items, lang, get):
            calls.append(len(items)); self.jobs["queue"] = {"running": False, "limit_at": time.time()}
    la = LA()
    monkeypatch.setattr(main, "laudio", lambda: la); monkeypatch.setattr(main, "API_KEY", "k")
    monkeypatch.setenv("NABIL_AUTO_VOICE", "9,12:math")
    n = {"s": 0}
    async def fast(sec):
        n["s"] += 1
        if n["s"] > 3:
            raise asyncio.CancelledError
    monkeypatch.setattr(main.asyncio, "sleep", fast)
    try:
        asyncio.run(main._auto_voice_loop())
    except asyncio.CancelledError:
        pass
    assert len(calls) == 1 and calls[0] > 40, "grade 9 + grade 12 maths started once, then it waits for Google's reset"
