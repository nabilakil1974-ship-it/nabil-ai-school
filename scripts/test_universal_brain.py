"""Offline regression tests for the NABIL Universal Brain planning adapter."""
import unittest
from app.services.nabil_universal_brain import (
    analyze_question_structure,
    build_reasoning_plan,
    build_universal_brain_directive,
)


class UniversalBrainTests(unittest.TestCase):
    def test_empty_question_is_empty(self):
        self.assertEqual(analyze_question_structure(""), {
            "is_multi_part": False, "parts_count": 0, "parts": []
        })

    def test_single_question_is_not_split(self):
        result = analyze_question_structure("احسب قيمة x إذا كان 2x = 8")
        self.assertFalse(result["is_multi_part"])
        self.assertEqual(result["parts_count"], 1)
        self.assertIn("2x = 8", result["parts"][0]["content"])

    def test_arabic_numbered_parts_are_preserved_in_order(self):
        result = analyze_question_structure("السؤال 1: احسب x\\nالسؤال 2: استنتج y")
        self.assertTrue(result["is_multi_part"])
        self.assertEqual(result["parts_count"], 2)
        self.assertIn("احسب x", result["parts"][0]["content"])
        self.assertIn("استنتج y", result["parts"][1]["content"])

    def test_reasoning_plan_contains_verification(self):
        plan = build_reasoning_plan({"label": "السؤال الأول"}, {"subject": "رياضيات"})
        self.assertEqual(len(plan), 4)
        self.assertTrue(any("مراجعة النتيجة" in item for item in plan))

    def test_source_backed_mode_sets_evidence_boundary(self):
        prompt = build_universal_brain_directive(
            "اشرح الصفحة", {"subject": "علوم"}, source_backed=True
        )
        self.assertIn("NABIL_UNIVERSAL_BRAIN_PLANNER_V1", prompt)
        self.assertIn("المقاطع والصفحات المسترجعة فعلياً", prompt)
        self.assertIn("لا تخترع", prompt)


if __name__ == "__main__":
    unittest.main()
