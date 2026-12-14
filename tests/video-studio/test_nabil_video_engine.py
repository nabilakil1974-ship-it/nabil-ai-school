import unittest
from app.services.nabil_video_engine import allocate_scene_timeline
class TimelineTests(unittest.TestCase):
 def test_duration_covered_without_gaps(self):
  p={"scenes":[{"concept":"A","narration":"one two three"},{"concept":"B","narration":"four five six seven"},{"concept":"C","narration":"eight"}]}
  s=allocate_scene_timeline(p,12.0);self.assertEqual(s[0]["start"],0.0);self.assertEqual(s[-1]["end"],12.0)
  for a,b in zip(s,s[1:]):self.assertAlmostEqual(a["end"],b["start"],places=6)
 def test_requires_two_beats(self):
  with self.assertRaises(ValueError):allocate_scene_timeline({"scenes":[]},4)
 def test_preserves_exact_audio_duration(self):
  s=allocate_scene_timeline({"scenes":[{"narration":"one"},{"narration":"two three"}]},9.73)
  self.assertAlmostEqual(s[-1]["end"],9.73,places=6)
if __name__=="__main__":unittest.main()
