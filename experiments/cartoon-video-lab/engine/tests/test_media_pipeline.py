import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from media_pipeline import make_voice_map, find_sound_effect, verify_video, mix_soundtrack


class MediaPipelineTests(unittest.TestCase):
    def test_character_voice_map_is_stable(self):
        characters = [{"name": "ليلى"}, {"name": "رامي"}, {"name": "سامي"}]
        first = make_voice_map(characters)
        second = make_voice_map(characters)
        self.assertEqual(first, second)
        self.assertEqual(len(set(first.values())), 3)
        self.assertIn("ليلى", first)

    def test_sound_effect_lookup_uses_local_filename_tags(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            effect = root / "wind_forest.wav"
            effect.write_bytes(b"")
            selected = find_sound_effect("wind in the forest", {"sfx_dir": str(root)})
            self.assertEqual(selected, effect)

    def test_quality_gate_rejects_video_without_audio(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "movie.mp4"
            path.write_bytes(b"x" * 100001)
            payload = {"streams": [{"codec_type": "video", "width": 1080, "height": 1920}],
                       "format": {"duration": "45"}}
            with patch("media_pipeline.subprocess.run", return_value=SimpleNamespace(stdout=json.dumps(payload))):
                with self.assertRaisesRegex(RuntimeError, "audio stream is required"):
                    verify_video(path, 45)

    def test_soundtrack_mixer_builds_one_mix(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            voice = root / "voice.mp3"
            voice.write_bytes(b"voice")
            output = root / "mix.m4a"
            with patch("media_pipeline.subprocess.run") as run:
                mix_soundtrack(voice, output, 45, {}, [])
                args = run.call_args.args[0]
                self.assertIn("-filter_complex", args)
                self.assertTrue(any("amix=inputs=1" in item for item in args))


if __name__ == "__main__":
    unittest.main()
