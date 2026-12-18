import sys
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))

import openrouter_student_keys as osk


class PowerPointStructuredAuthoringTests(unittest.TestCase):
    def test_prompt_requests_structured_editable_slide_content(self):
        prompt = osk._pptx_prompt(osk.PowerPointRequest(
            title="Limits", subject="Mathematics", grade="Grade 12", language="French"
        ))
        self.assertIn("كائن JSON فقط", prompt)
        self.assertIn('"slides"', prompt)
        self.assertIn('"teacher_notes"', prompt)
        self.assertIn("لا تُنشئ ملفاً ولا تكتب شيفرة برمجية", prompt)
        self.assertNotIn("PptxGenJS", prompt)
        self.assertNotIn("OpenRouter hosted Linux shell", prompt)

    def test_generation_worker_has_no_shell_tool_or_container_protocol(self):
        import inspect
        source = inspect.getsource(osk._pptx_execute_job)
        self.assertIn("/chat/completions", source)
        self.assertIn("render_pptx", source)
        self.assertNotIn("openrouter:shell", source)
        self.assertNotIn("/containers/", source)
        self.assertNotIn("shell_call", source)


if __name__ == "__main__":
    unittest.main()
