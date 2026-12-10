import asyncio
import json
import unittest
from unittest.mock import patch

import main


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
        self.aio = type("Aio", (), {"models": FakeModels()})()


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
        self.assertTrue(line.endswith("\\n"))
        self.assertEqual(json.loads(line), {"type": "delta", "text": "أهلاً"})


if __name__ == "__main__":
    unittest.main()
