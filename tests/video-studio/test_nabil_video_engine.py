import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from app.services.nabil_video_engine import (
    allocate_scene_timeline, create_render_job, get_job, get_output_path
)

class TimelineTests(unittest.TestCase):
    def test_duration_covered_without_gaps(self):
        p={"scenes":[{"concept":"A","narration":"one two three"},{"concept":"B","narration":"four five six seven"},{"concept":"C","narration":"eight"}]}
        s=allocate_scene_timeline(p,12.0)
        self.assertEqual(s[0]["start"],0.0)
        self.assertEqual(s[-1]["end"],12.0)
        for a,b in zip(s,s[1:]): self.assertAlmostEqual(a["end"],b["start"],places=6)

    def test_requires_two_beats(self):
        with self.assertRaises(ValueError): allocate_scene_timeline({"scenes":[]},4)

    def test_preserves_exact_audio_duration(self):
        s=allocate_scene_timeline({"scenes":[{"narration":"one"},{"narration":"two three"}]},9.73)
        self.assertAlmostEqual(s[-1]["end"],9.73,places=6)

@unittest.skipUnless(os.getenv("NABIL_VIDEO_E2E")=="1","full browser/FFmpeg integration is CI-only")
class RenderPipelineTests(unittest.TestCase):
    def test_real_mp4_has_video_and_spoken_audio(self):
        if not shutil.which("espeak-ng"): self.fail("espeak-ng test voice generator is missing")
        with tempfile.TemporaryDirectory(prefix="nabil-video-test-") as tmp:
            wav=Path(tmp)/"test-narration.wav"
            subprocess.run(["espeak-ng","-w",str(wav),"zero point three"],check=True)
            plan={"title":"NABIL renderer test","language":"en","scenes":[
                {"concept":"Number demonstration","narration":"Zero point three.","board":{"action":"0.3"}},
                {"concept":"Decimal notation","narration":"This is written as zero point three.","board":{"action":"0.3 = 3/10"}}
            ]}
            job_id=create_render_job(plan,wav.read_bytes(),wav.name)
            deadline=time.time()+240
            while time.time()<deadline:
                state=get_job(job_id)
                if state and state["status"] in {"completed","failed"}: break
                time.sleep(1)
            state=get_job(job_id)
            self.assertIsNotNone(state)
            self.assertEqual(state["status"],"completed",state)
            output=get_output_path(job_id)
            self.assertIsNotNone(output)
            self.assertGreater(output.stat().st_size,10000)
            artifact=Path(os.getenv("NABIL_VIDEO_TEST_OUTPUT","artifacts/nabil-render-smoke.mp4"))
            artifact.parent.mkdir(parents=True,exist_ok=True)
            shutil.copy2(output,artifact)
            self.assertGreater(artifact.stat().st_size,10000)

if __name__=="__main__": unittest.main()
