"""Natural voice: MP3 from the neural voice, cached, Lebanese voices by name, empty text refused."""
import asyncio, unittest
import tts

calls = []
class FakeComm:
    def __init__(self, text, voice, rate="+0%"): calls.append((text, voice)); self.text = text
    async def stream(self):
        yield {"type": "WordBoundary"}
        yield {"type": "audio", "data": b"ID3" + b"\x00" * 600}

class TTSTest(unittest.TestCase):
    def test_voice_and_cache(self):
        a = asyncio.run(tts.synth("مرحبا يا أبطال", "layla", communicate=FakeComm))
        self.assertTrue(a.startswith(b"ID3"))
        self.assertEqual(calls[-1][1], "ar-LB-LaylaNeural")
        n = len(calls); asyncio.run(tts.synth("مرحبا يا أبطال", "layla", communicate=FakeComm))
        self.assertEqual(len(calls), n, "same sentence served from memory")
        self.assertEqual(tts.voice_name("unknown"), "ar-LB-RamiNeural")

    def test_empty_refused(self):
        with self.assertRaises(ValueError):
            asyncio.run(tts.synth("   ", communicate=FakeComm))

if __name__ == "__main__":
    unittest.main()
