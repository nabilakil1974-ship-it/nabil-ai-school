"""Lesson scripts (made once, cached, every figure checked), free local answer matching, and the locked image system."""
import asyncio, json, os, tempfile, unittest
os.environ.setdefault("NABIL_ALLOW_SQLITE", "1")
import accounts, images, library, teach

SCRIPT = {"title": "Functional groups", "goals": ["identify groups"], "sections": [
    {"heading": "Alcohols", "steps": [{"board": [{"k": "t", "text": "Alcohol: R–OH"}, {"k": "fig", "fig": {"kind": "molecule", "smiles": "CCO", "name": "ethanol"}}], "say": "هيدا الإيثانول"}],
     "check": {"question": "Group in CH3OH?", "answers": ["alcohol", "hydroxyl"], "explain": "OH on a saturated carbon"}},
    {"heading": "Acids", "steps": [{"board": [{"k": "f", "latex": "R-COOH"}, {"k": "fig", "fig": {"kind": "molecule", "smiles": "C(C)(C)(C)(C)C", "name": "impossible"}}], "say": "الحمض"}],
     "check": {"question": "How many carbons in ethanoic acid?", "answers": ["2"], "explain": ""}}], "summary": ["OH: alcohol", "COOH: acid"]}


class TeachTest(unittest.TestCase):
    def setUp(self):
        self.store = accounts.Store("sqlite:///" + tempfile.mktemp(suffix=".db"))
        self.calls = 0

        async def gen(system, prompt):
            self.calls += 1
            return json.dumps(SCRIPT), 1000, 2000
        self.teacher = teach.Teacher(self.store, gen, "gemini-3.5-flash-lite")
        library.source = self._source                    # no network in tests

    async def _source(self, lesson_id):
        return {"lesson": library.lesson(lesson_id), "kind": "title", "text": "", "figs": {}}

    def test_script_made_once_and_wrong_figure_dropped(self):
        lid = library.lessons(12, "chemistry")[0]["id"]
        s = asyncio.run(self.teacher.script(lid, "en"))
        self.assertEqual(len(s["sections"]), 2)
        self.assertFalse(s["cached"])
        figs = [i for sec in s["sections"] for st in sec["steps"] for i in st["board"] if i["k"] == "fig"]
        self.assertEqual(len(figs), 1, "the impossible molecule must never reach the board")
        self.assertTrue(any("figure dropped" in n for n in s["notes"]))
        self.assertTrue(asyncio.run(self.teacher.script(lid, "en"))["cached"])
        self.assertEqual(self.calls, 1, "a second student gets the saved lesson with no AI call")

    def test_bad_script_refused(self):
        with self.assertRaises(teach.ScriptError):
            teach.validate({"sections": [SCRIPT["sections"][0]]}, {})

    def test_local_answer_match(self):
        self.assertTrue(teach.local_match("Alcohol.", ["alcohol"]))
        self.assertTrue(teach.local_match("x = 0.5", ["1/2"]))
        self.assertTrue(teach.local_match("٢", ["2"]))
        self.assertFalse(teach.local_match("ketone", ["alcohol"]))

    def test_images_locked_and_budgeted(self):
        q = images.ImageQuota(self.store)
        self.assertEqual(asyncio.run(images.illustrate(q, "s1", "x"))["error"], "locked")
        p = q.plan("s1")
        self.assertEqual((p["model"], p["size"]), ("gemini-nano-banana-3", "2K"))
        self.assertTrue(q.reserve("s1", p)); q.settle("s1", p, None)
        self.assertEqual(q.status("s1")["images"], 0, "a failed image is given back")


if __name__ == "__main__":
    unittest.main()
