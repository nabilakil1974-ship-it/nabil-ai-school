import os
import unittest
from unittest.mock import patch

from openrouter_video import choose_model, estimate_video_request, _duration, settings


class OpenRouterVideoTests(unittest.TestCase):
    def setUp(self):
        self.models = [
            {
                "id": "test/video-audio",
                "name": "Test video audio",
                "supported_durations": [4, 6, 8],
                "supported_resolutions": ["720p"],
                "supported_aspect_ratios": ["9:16", "16:9"],
                "generate_audio": True,
                "pricing_skus": {"duration_seconds_with_audio": "0.04", "duration_seconds_without_audio": "0.02"},
            },
            {
                "id": "test/video-landscape",
                "supported_durations": [5, 10],
                "supported_aspect_ratios": ["16:9"],
                "pricing_skus": {"duration_seconds_without_audio": "0.001"},
            },
        ]

    def test_model_selection_requires_portrait_and_prefers_audio(self):
        self.assertEqual(choose_model(self.models)["id"], "test/video-audio")

    def test_cost_estimate_counts_billable_clips(self):
        estimate = estimate_video_request(self.models, 45)
        self.assertEqual(estimate["clip_count"], 6)
        self.assertEqual(estimate["estimated_output_seconds"], 48)
        self.assertEqual(estimate["estimated_cost_usd"], 1.92)

    def test_duration_uses_supported_values(self):
        model = self.models[0]
        self.assertEqual(_duration(model, 7.2), 8)

    def test_clip_count_is_capped_before_any_paid_job(self):
        with self.assertRaisesRegex(RuntimeError, "caps a film at 18 clips"):
            estimate_video_request(self.models, 180)

    def test_requested_landscape_only_model_is_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "does not support 9:16"):
            choose_model(self.models, "test/video-landscape")

    def test_story_director_defaults_to_free_router(self):
        with patch.dict(os.environ, {"NABIL_VIDEO_OPENROUTER_API_KEY": "test-key"}, clear=True):
            key, origin, story_model = settings()
        self.assertEqual(key, "test-key")
        self.assertEqual(origin, "https://openrouter.ai")
        self.assertEqual(story_model, "openrouter/free")


if __name__ == "__main__":
    unittest.main()
