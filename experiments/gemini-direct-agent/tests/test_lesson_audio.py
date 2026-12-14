"""Lessons read once by Gemini's voice: each step saved as MP3, served only while its text is current, the job waits on the
per-minute free limit and stops (resumable) on the daily one."""
import asyncio, math, os, struct, sys, tempfile, unittest
os.environ["NABIL_ALLOW_SQLITE"] = "1"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import accounts, lesson_audio as LA

SCRIPT = {"sections": [{"heading": "a", "steps": [{"say": "أهلا، اليوم منحكي عن \\(\\frac{3}{4}\\) و 5 cm."}, {"say": "تاني خطوة."}]},
                       {"heading": "b", "steps": [{"say": "تالت خطوة."}]}]}


def pcm(sec=0.5):
    return b"".join(struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * i / 24000))) for i in range(int(24000 * sec)))


class T(unittest.TestCase):
    def setUp(self):
        self.store = accounts.Store("sqlite:///" + tempfile.mktemp(suffix=".db"))

    def test_spoken(self):
        t = LA.spoken(SCRIPT["sections"][0]["steps"][0]["say"])
        self.assertIn("3 على 4", t); self.assertIn("5 سنتيمتر", t); self.assertNotIn("\\", t)

    def test_generate_serve_and_stale(self):
        said = []
        async def synth(text):
            said.append(text); return pcm()
        a = LA.LessonAudio(self.store, synth)
        asyncio.run(a.generate(SCRIPT, "L1", "en"))
        st = a.status(SCRIPT, "L1", "en")
        self.assertEqual((st["total"], st["done"]), (3, 3)); self.assertIn("خلص", st["message"])
        mp3 = a.get(SCRIPT, "L1", "en", 0, 0)
        self.assertTrue(mp3 and (mp3[:3] == b"ID3" or mp3[0] == 0xFF), "an MP3 is saved")
        self.assertLess(len(mp3), 20000, "small file (48 kbps)")
        asyncio.run(a.generate(SCRIPT, "L1", "en")); self.assertEqual(len(said), 3, "nothing is generated twice")
        changed = {"sections": [{"heading": "a", "steps": [{"say": "نص جديد."}, {"say": "تاني خطوة."}]}, SCRIPT["sections"][1]]}
        self.assertIsNone(a.get(changed, "L1", "en", 0, 0), "a rewritten step is never played with old audio")
        self.assertIsNotNone(a.get(changed, "L1", "en", 0, 1))

    def test_daily_limit_is_resumable(self):
        n = {"c": 0}
        async def synth(text):
            n["c"] += 1
            if n["c"] == 2:
                raise RuntimeError("429 RESOURCE_EXHAUSTED: GenerateRequestsPerDay quota exceeded")
            return pcm()
        a = LA.LessonAudio(self.store, synth)
        asyncio.run(a.generate(SCRIPT, "L2", "en"))
        st = a.status(SCRIPT, "L2", "en")
        self.assertEqual(st["done"], 1); self.assertIn("بكرا", st["message"])
        asyncio.run(a.generate(SCRIPT, "L2", "en"))
        self.assertEqual(a.status(SCRIPT, "L2", "en")["done"], 3, "the next run goes on from where it stopped")

    def test_minute_limit_waits(self):
        n = {"c": 0}
        async def synth(text):
            n["c"] += 1
            if n["c"] == 1:
                raise RuntimeError("429 RESOURCE_EXHAUSTED: GenerateRequestsPerMinute")
            return pcm()
        a = LA.LessonAudio(self.store, synth)
        orig = asyncio.sleep
        async def fast(s): await orig(0)
        LA.asyncio.sleep = fast
        try:
            asyncio.run(a.generate(SCRIPT, "L3", "en"))
        finally:
            LA.asyncio.sleep = orig
        self.assertEqual(a.status(SCRIPT, "L3", "en")["done"], 3)

    def test_many_lessons_stop_at_daily_limit_and_resume(self):
        n = {"c": 0, "limit": 5}
        async def synth(text):
            n["c"] += 1
            if n["c"] == n["limit"]:
                raise RuntimeError("429 RESOURCE_EXHAUSTED per day")
            return pcm()
        a = LA.LessonAudio(self.store, synth)
        async def get_script(i, lang): return SCRIPT
        items = [{"id": f"M{i}", "ar": f"درس {i}"} for i in range(3)]
        asyncio.run(a.generate_many(items, "en", get_script))
        self.assertIn("بكرا", a.jobs["queue"]["message"])
        self.assertEqual(a.status(SCRIPT, "M0", "en")["done"], 3); self.assertEqual(a.status(SCRIPT, "M1", "en")["done"], 1)
        n["limit"] = -1
        asyncio.run(a.generate_many(items, "en", get_script))
        self.assertIn("✅", a.jobs["queue"]["message"])
        self.assertEqual([a.status(SCRIPT, f"M{i}", "en")["done"] for i in range(3)], [3, 3, 3])
        self.assertEqual(n["c"], 5 + 5, "next day goes on from where it stopped; nothing is made twice")


if __name__ == "__main__":
    unittest.main()
