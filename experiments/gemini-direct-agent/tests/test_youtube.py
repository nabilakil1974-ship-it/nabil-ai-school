"""YouTube publishing and the video library, against a stand-in of Google's API (no network)."""
import os, sys, tempfile, unittest
from pathlib import Path
os.environ["NABIL_ALLOW_SQLITE"] = "1"; os.environ["YOUTUBE_CLIENT_ID"] = "cid"; os.environ["YOUTUBE_CLIENT_SECRET"] = "sec"
os.environ["NABIL_ADMIN_TOKEN"] = "x" * 20
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import accounts, library, youtube_publish as Y
from tests.fake_youtube import FakeYouTube

ITEM = {"id": "G12-CHE-LS-008", "grade": 12, "subject": "chemistry", "track": "LS", "ar": "المجموعات الوظيفية (الفصل 8)", "en": "Functional groups"}
SCRIPT = {"title": "Functional groups", "goals": ["Recognise the group"], "sections": [{"heading": "a", "steps": [{"say": "x"}]}], "summary": ["R–OH alcohol"]}


class T(unittest.TestCase):
    def setUp(self):
        self.store = accounts.Store("sqlite:///" + tempfile.mktemp(suffix=".db"))
        self.mp4 = Path(tempfile.mktemp(suffix=".mp4")); self.mp4.write_bytes(b"\0" * 50000)

    def yt(self, **kw):
        f = FakeYouTube(**kw); return f, Y.YouTube(self.store, transport=f.transport)

    def test_state_and_link(self):
        self.assertTrue(Y.check_state(Y.make_state())); self.assertFalse(Y.check_state("1.bad"))
        link = Y.auth_link("https://nabil-one-assistant-trial.onrender.com")
        self.assertIn("access_type=offline", link); self.assertIn("youtube.upload", link)
        self.assertIn("redirect_uri=https%3A%2F%2Fnabil-one-assistant-trial.onrender.com%2Fapi%2Fyoutube%2Fcallback", link)

    def test_only_the_nabil_channel_can_be_linked(self):
        f, y = self.yt(handle="@someoneelse")
        with self.assertRaises(Y.YouTubeError):
            y.connect("CODE", "https://x")
        self.assertIsNone(y.connected())
        f, y = self.yt()
        self.assertEqual(y.connect("CODE", "https://x")["channel"], "Nabil Akil")
        self.assertEqual(y.connected()["refresh_token"], "RT1")

    def test_publish_title_playlists_once(self):
        f, y = self.yt(); y.connect("CODE", "https://x")
        row = y.publish(self.mp4, ITEM, SCRIPT, "en")
        up = f.uploads[0]
        self.assertEqual(up["snippet"]["title"], "الكيمياء — الثالث ثانوي علوم الحياة — المجموعات الوظيفية (الفصل 8) | Functional groups")
        self.assertIn("NABIL AI", up["snippet"]["description"]); self.assertEqual(up["status"]["privacyStatus"], "public")
        self.assertEqual(set(f.playlists), {"الكيمياء — NABIL AI", "الثالث ثانوي — NABIL AI", "الثالث ثانوي علوم الحياة — NABIL AI"},
                         "subject, grade and track playlists created")
        self.assertEqual(len(f.items), 3, "the video is in all three")
        self.assertEqual((row["status"], row["youtube_id"], row["privacy"]), ("done", "VID1", "private"))
        y.publish(self.mp4, ITEM, SCRIPT, "en")
        self.assertEqual(len(f.uploads), 1, "the same lesson version is never uploaded twice")
        v = y.videos("G12-CHE-LS-008")[0]
        self.assertEqual(v["url"], "https://www.youtube.com/watch?v=VID1"); self.assertIn("/embed/VID1", v["embed"])

    def test_failed_step_is_retried_without_a_second_upload(self):
        f, y = self.yt(fail_playlist_once=True); y.connect("CODE", "https://x")
        with self.assertRaises(Y.YouTubeError):
            y.publish(self.mp4, ITEM, SCRIPT, "en")
        key = Y.version_key(ITEM["id"], "en", SCRIPT)
        self.assertEqual(y.video(key)["status"], "failed"); self.assertTrue(y.video(key)["error"])
        y2 = Y.YouTube(self.store, transport=f.transport)            # e.g. after a restart: the token is refreshed
        y2.publish(self.mp4, ITEM, SCRIPT, "en")
        self.assertEqual(len(f.uploads), 1, "the retry does not upload the file again"); self.assertEqual(y2.video(key)["status"], "done")
        self.assertTrue(any("oauth2.googleapis.com" in c for c in f.calls[-12:]))

    def test_import_links_only_exact_lessons(self):
        f, y = self.yt(existing=[("OLD1", "درس المجموعات الوظيفية (الفصل 8) — كيمياء"), ("OLD2", "Vlog: my weekend"),
                                 ("OLD3", "الدوال الكسرية")])          # two lessons have this name: not linked (no guessing)
        y.connect("CODE", "https://x")
        r = y.import_channel(library.catalog())
        self.assertEqual(r, {"seen": 3, "linked": 1})
        v = y.videos("G12-CHE-LS-008")
        self.assertEqual(v[0]["youtube_id"], "OLD1"); self.assertEqual(v[0]["status"], "imported")
        self.assertEqual(y.import_channel(library.catalog())["linked"], 0, "importing again adds nothing")

    def test_all_boxes_must_be_ticked(self):
        f, y = self.yt()
        orig = f.handler
        def partial(req):
            r = orig(req)
            if req.url.host == "oauth2.googleapis.com" and b"authorization_code" in req.content:
                import httpx
                return httpx.Response(200, json={"access_token": "AT1", "refresh_token": "RT1", "expires_in": 3599,
                                                 "scope": "https://www.googleapis.com/auth/youtube.upload"})
            return r
        import httpx
        y.transport = httpx.MockTransport(partial)
        with self.assertRaises(Y.YouTubeError) as e:
            y.connect("CODE", "https://x")
        self.assertIn("المربّعين", str(e.exception)); self.assertIsNone(y.connected())

    def test_trial_and_rami_versions(self):
        f, y = self.yt(); y.connect("CODE", "https://x")
        t = y.publish(self.mp4, ITEM, SCRIPT, "en", voice="rami", trial=True)
        self.assertTrue(f.uploads[0]["snippet"]["title"].startswith("تجربة — ")); self.assertEqual(f.items, [], "a trial is outside the playlists")
        self.assertEqual(t["status"], "trial"); self.assertEqual(y.videos("G12-CHE-LS-008"), [], "and outside the lesson library")
        y.publish(self.mp4, ITEM, SCRIPT, "en", voice="rami")
        y.publish(self.mp4, ITEM, SCRIPT, "en")
        self.assertEqual(len(f.uploads), 3, "the Gemini-voiced lesson is published even after a Rami-voiced one")
        self.assertEqual(len(y.videos("G12-CHE-LS-008")), 2)


if __name__ == "__main__":
    unittest.main()
