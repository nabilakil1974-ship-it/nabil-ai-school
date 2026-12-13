"""The single assistant runs the platform tools that used to live in the LiveKit agent."""
import asyncio
import json
import types as pytypes
import unittest
from unittest.mock import patch

from google.genai import types

import main
main.REQUIRE_LOGIN = False  # tool loop only; accounts are tested in test_accounts.py
import nabil_tools


def chunk(*parts):
    return types.GenerateContentResponse(candidates=[types.Candidate(content=types.Content(role="model", parts=list(parts)))])


class FakeModels:
    def __init__(self):
        self.calls = []

    async def generate_content_stream(self, **kwargs):
        self.calls.append(kwargs)
        first = len(self.calls) == 1

        async def chunks():
            if first:
                yield chunk(types.Part(function_call=types.FunctionCall(name="open_school_book", args={"subject": "physics", "grade": 9, "page": 45, "exercise": 3})))
            else:
                yield chunk(types.Part(text="هيدا التمرين 3 من كتابك صفحة 45."))
        return chunks()


class ToolLoopTest(unittest.TestCase):
    def test_tool_call_then_answer(self):
        models = FakeModels()
        client = pytypes.SimpleNamespace(aio=pytypes.SimpleNamespace(models=models))
        seen = {}

        async def fake_post(path, payload, timeout):
            seen[path] = payload
            if path == "/api/voice/book":
                return {"ok": True, "title": "physics G 9 — صفحة 45", "note": "حلّو", "text": "Exercise 3: a car moves..."}
            return {"ok": False}

        async def fake_screen(room):
            return "Grade 9 board: Ohm's law" if room else ""

        async def collect():
            with patch.object(main, "API_KEY", "k"), patch.object(main.genai, "Client", lambda **kw: client), \
                    patch.object(nabil_tools, "_post", fake_post), patch.object(nabil_tools, "screen_context", fake_screen):
                response = await main.chat_stream(main.MessageRequest(message="حلّلي تمرين 3 صفحة 45 بكتاب الفيزياء", room="nabil-live-x"))
                return [json.loads(line) async for line in response.body_iterator]

        events = asyncio.run(collect())
        kinds = [e["type"] for e in events]
        self.assertEqual(kinds, ["status", "delta", "done"])
        self.assertEqual(events[0]["tools"], ["open_school_book"])
        self.assertEqual(seen["/api/voice/book"]["page"], 45)
        # the second Gemini call carries the model's call and the tool result
        second = models.calls[1]["contents"]
        self.assertTrue(second[-2].parts[0].function_call)
        self.assertIn("Exercise 3", second[-1].parts[0].function_response.response["result"])
        # the board text reached Gemini with the pupil's message
        self.assertIn("Ohm's law", models.calls[0]["contents"][0].parts[0].text)
        self.assertTrue(models.calls[0]["config"].tools)

    def test_book_question_and_still_reading_pass_through(self):
        async def fake_post(path, payload, timeout):
            return {"ok": False, "error": "ambiguous", "note": "كتابك إنكليزي أو فرنسي؟", "options": ["A (إنكليزي)", "B (فرنسي)"]}
        with patch.object(nabil_tools, "_post", fake_post):
            out = asyncio.run(nabil_tools.run_tool("open_school_book", {"subject": "math", "grade": 9}, "s"))
        self.assertIn("إنكليزي أو فرنسي", out)
        self.assertIn("B (فرنسي)", out)

    def test_library_and_brain(self):
        async def fake_post(path, payload, timeout):
            if path == "/api/voice/library":
                return {"ok": True, "title": "دورة 2017", "question": "Q1", "text": "Exercise 1 ..."}
            return {"ok": True, "answer": "القرار 1130 ..."}
        with patch.object(nabil_tools, "_post", fake_post):
            self.assertIn("السؤال المطلوب: Q1", asyncio.run(nabil_tools.run_tool("open_nabil_library", {"kind": "exam", "year": 2017, "session": 1}, "s")))
            self.assertIn("1130", asyncio.run(nabil_tools.run_tool("ask_nabil_brain", {"question": "شو واجبات المدير"}, "s")))


if __name__ == "__main__":
    unittest.main()
