"""«▶ عرض الدرس كفيديو» on a code (Ustaz Nabil 26/12): every step is read by the platform's paid voice on the code's own
OpenRouter key (the same Nabil voice as the board), two tries per step, never a free voice instead; the video is charged once
(×2 of the real voice cost) and never sent to YouTube. A step that cannot be voiced stops the video and charges only what was spent."""
import asyncio, os, sys, tempfile
os.environ["NABIL_ALLOW_SQLITE"] = "1"; os.environ["DATABASE_URL"] = "sqlite:///" + tempfile.mktemp(suffix=".db")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import main, lesson_audio, lesson_video

ok = True
def check(c, w):
    global ok; print(("PASS " if c else "FAIL ") + w, flush=True); ok = ok and c

SCRIPT = {"title": "الجهاز التنفسي", "sections": [{"heading": "مسار الهواء", "steps": [
    {"say": "يدخل الهواء من الأنف.", "board": [{"k": "t", "text": "الأنف"}]},
    {"say": "ثم ينزل إلى الرغامى.", "board": [{"k": "t", "text": "الرغامى"}]},
    {"say": "ويصل إلى الرئتين.", "board": [{"k": "t", "text": "الرئتان"}]}]}]}

calls, free, settled, launched = [], [], [], []
async def fake_or(key, text, info=None):
    calls.append((key, text))
    if FAIL_ON and text.startswith(FAIL_ON):
        raise RuntimeError("openrouter tts 500")
    return b"\x00\x01" * 2400
async def no_free(*a, **k):
    free.append(a); raise AssertionError("a free voice must never be used on a code")
async def fake_settle(h, ok_, **kw):
    settled.append((ok_, kw)); return {}
lesson_audio.openrouter_pcm = fake_or
main.tts.synth = no_free
lesson_audio.gemini_pcm = no_free
lesson_audio.mp3_of = lambda pcm: b"ID3" + pcm[:10]
main.wallet.settle = fake_settle
lesson_video.launch = lambda jid, script, audio: launched.append(audio)
lesson_video._set = lambda jid, **kw: None
lesson_video.fail = lambda jid, msg: launched.append(("failed", msg))

FAIL_ON = ""
asyncio.run(main._video_job("j1", SCRIPT, "g07-sci-001", "ar", publish=False, or_key="sk-code-1", hold=object()))
check(len(calls) == 3 and all(k == "sk-code-1" for k, _ in calls), "each of the 3 steps read once on the code's own key")
check(not free, "no free voice (Rami, Hamed or Google's free share) on a code")
check(len(launched) == 1 and isinstance(launched[0], list) and len(launched[0]) == 3, "the video is rendered with the 3 voiced steps")
check(len(settled) == 1 and settled[0][0] is True and settled[0][1]["real_cost"] > 0 and settled[0][1]["key_cost"] == settled[0][1]["real_cost"],
      "charged once, real cost on the code's key (×2 applied by the wallet)")

calls.clear(); settled.clear(); launched.clear()
FAIL_ON = "ثم"
asyncio.run(main._video_job("j2", SCRIPT, "g07-sci-001", "ar", publish=False, or_key="sk-code-1", hold=object()))
check(sum(1 for _, t in calls if t.startswith("ثم")) == 2, "a step that fails is tried twice on the same key")
check(launched and launched[0][0] == "failed", "the video stops instead of using another voice")
check(len(settled) == 1 and settled[0][0] is False and settled[0][1]["key_cost"] > 0, "only what was really spent is taken, no profit")
check(not free, "still no free voice after a failure")

# 26/12: the first video of a lesson goes up once; later students get that copy (nothing charged); YouTube's daily limit waits
class FakeYT:
    def __init__(self): self.calls = 0; self.rows = []
    def videos(self, lesson_id=""): return [r for r in self.rows if r["lesson_id"] == lesson_id]
    def connected(self): return {"channel_title": "Nabil Akil"}
    def publish(self, path, item, script, lang, voice, trial):
        self.calls += 1
        if self.calls == 1: raise main.youtube_publish.YouTubeError("وصلنا حدّ يوتيوب اليومي. بيرجع يجرّب بكرا.")
        row = {"lesson_id": item["id"], "board_lang": lang, "youtube_id": "abc123", "privacy": "public", "playlists": "[]",
               "url": "https://www.youtube.com/watch?v=abc123", "embed": "https://www.youtube-nocookie.com/embed/abc123", "title": "t"}
        self.rows.append(row); return row
fy = FakeYT(); main.yt = lambda: fy
main.youtube_publish.configured = lambda: True
main._YT_WAIT = 0
check(main._ready_on_youtube("g07-sci-001", "ar") is None, "no video on the channel yet: the student's video is made")
state = {}
lesson_video.get = lambda jid: {"status": "done"}
lesson_video.output = lambda jid: "/tmp/x.mp4"
lesson_video._set = lambda jid, **kw: state.update(kw)
asyncio.run(main._publish_after("j3", {"id": "g07-sci-001"}, SCRIPT, "ar"))
check(fy.calls == 2 and state["youtube"]["status"] == "done", "YouTube's daily limit: the video waits in line and goes up by itself")
r = main._ready_on_youtube("g07-sci-001", "ar")
check(bool(r) and r["embed"].endswith("abc123"), "the next student gets the channel copy (no new video, nothing charged)")
check(main._ready_on_youtube("g07-sci-001", "fr") is None, "a French board does not get the Arabic copy: its own video is made")
print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
