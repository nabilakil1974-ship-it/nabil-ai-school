import json
import sys
import types as pytypes
import unittest
from unittest.mock import patch

# The tests mock Gemini calls; allow running without installing the provider SDK.
try:
    from google import genai  # noqa: F401
except ImportError:
    google_pkg = sys.modules.setdefault("google", pytypes.ModuleType("google"))
    google_pkg.__path__ = []
    genai_module = pytypes.ModuleType("google.genai")
    genai_module.Client = lambda **kwargs: None
    types_module = pytypes.ModuleType("google.genai.types")
    types_module.GenerateContentConfig = lambda **kwargs: kwargs
    genai_module.types = types_module
    sys.modules["google.genai"] = genai_module
    sys.modules["google.genai.types"] = types_module
    google_pkg.genai = genai_module

import main
main.REQUIRE_LOGIN = False  # these tests cover the stream itself; accounts are tested in test_accounts.py


class FakeChunk:
    def __init__(self, text):
        self.text = text


class FakeModels:
    async def generate_content_stream(self, **kwargs):
        async def chunks():
            yield FakeChunk("مرحباً")
            yield FakeChunk(" بك")
        return chunks()


class FakeClient:
    def __init__(self, **kwargs):
        self.aio = pytypes.SimpleNamespace(models=FakeModels())


class GeminiStreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_stream_emits_deltas_and_done(self):
        with patch.object(main, "API_KEY", "test-key"), patch.object(main.genai, "Client", FakeClient):
            response = await main.chat_stream(main.MessageRequest(message="مرحبا"))
            events = []
            async for line in response.body_iterator:
                events.append(json.loads(line))
        self.assertEqual(events, [
            {"type": "delta", "text": "مرحباً"},
            {"type": "delta", "text": " بك"},
            {"type": "done"},
        ])

    async def test_missing_api_key_is_rejected(self):
        with patch.object(main, "API_KEY", ""):
            with self.assertRaises(main.HTTPException) as raised:
                await main.chat_stream(main.MessageRequest(message="مرحبا"))
        self.assertEqual(raised.exception.status_code, 503)

    async def test_health_does_not_need_provider_connection(self):
        result = await main.health()
        self.assertTrue(result["ok"])
        self.assertEqual(result["service"], "nabil-gemini-direct-agent")

    def test_message_validation(self):
        with self.assertRaises(Exception):
            main.MessageRequest(message="")

    def test_ndjson_is_utf8_json_line(self):
        line = main.ndjson({"type": "delta", "text": "أهلاً"})
        self.assertTrue(line.endswith("\n"))
        self.assertEqual(json.loads(line), {"type": "delta", "text": "أهلاً"})


if __name__ == "__main__":
    unittest.main()


def test_gemini_json_with_single_backslash_latex():
    """The exam that failed live: «Invalid \\escape» from LaTeX written with single backslashes."""
    import exams, teach
    raw = r'{"title":"t","q":"احسب \(\frac{3}{4}\times 2\) cm","a":"line1\nline2"}'
    for f in (exams._json, teach._json_of):
        d = f(raw)
        assert d["q"] == r"احسب \(\frac{3}{4}\times 2\) cm" and d["a"] == "line1\nline2"
