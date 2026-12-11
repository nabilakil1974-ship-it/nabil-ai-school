import io
import unittest
import wave

from voice_clone import VoiceAudioError, _validate_wav, create_replicated_voice


def make_wav(*, rate=24000, channels=1, width=2, seconds=60):
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(width)
        wav.setframerate(rate)
        wav.writeframes(b"\x00" * int(rate * channels * width * seconds))
    return output.getvalue()


class VoiceCloneAudioTests(unittest.TestCase):
    def test_accepts_reference_format(self):
        duration = _validate_wav(make_wav(), "reference", min_seconds=55)
        self.assertEqual(duration, 60)

    def test_rejects_wrong_sample_rate(self):
        with self.assertRaises(VoiceAudioError):
            _validate_wav(make_wav(rate=44100), "reference")

    def test_rejects_stereo(self):
        with self.assertRaises(VoiceAudioError):
            _validate_wav(make_wav(channels=2), "reference")

    def test_rejects_non_pcm16(self):
        with self.assertRaises(VoiceAudioError):
            _validate_wav(make_wav(width=1), "reference")

    def test_replication_requires_real_consent_recording(self):
        reference = make_wav()
        consent = make_wav(seconds=1)
        with self.assertRaises(VoiceAudioError):
            create_replicated_voice(reference, consent)


if __name__ == "__main__":
    unittest.main()
