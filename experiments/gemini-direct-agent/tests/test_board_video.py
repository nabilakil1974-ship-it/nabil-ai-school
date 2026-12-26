"""«▶ عرض الدرس كفيديو» on the main board (Ustaz Nabil 26/12): the phone records the explanation and sends the file; this service only
puts it on the channel, once per file, and only for a valid activation code. Nothing is generated or charged here."""
import asyncio, os, sys, tempfile
os.environ["NABIL_ALLOW_SQLITE"] = "1"; os.environ["DATABASE_URL"] = "sqlite:///" + tempfile.mktemp(suffix=".db")
os.environ["NABIL_BOARD_VIDEO_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import main
from fastapi.testclient import TestClient

ok = True
def check(c, w):
    global ok; print(("PASS " if c else "FAIL ") + w, flush=True); ok = ok and c

class FakeYT:
    def __init__(self): self.calls = []
    def connected(self): return {"channel_title": "Nabil Akil"}
    def publish_board(self, path, key, title, ctype):
        self.calls.append((str(path), key, title, ctype)); return {"youtube_id": "abc123", "privacy": "private"}
fy = FakeYT()
main.yt = lambda: fy
main.youtube_publish.configured = lambda: True
from types import SimpleNamespace
main.openrouter_student_keys.row_by_session = lambda s: SimpleNamespace(id=1, status="active") if s == "good" else None
c = TestClient(main.app)
VID = b"\x1aE\xdf\xa3" + os.urandom(60000)
H = {"content-type": "video/webm", "x-nabil-code-session": "good", "x-video-title": "%D8%AE%D8%B1%D9%8A%D8%B7%D8%A9%20%D9%84%D8%A8%D9%86%D8%A7%D9%86"}

r = c.post("/api/board-video", content=VID, headers={**H, "x-nabil-code-session": "bad"})
check(r.status_code == 403, "no valid activation code: refused")
r = c.post("/api/board-video", content=VID, headers={**H, "content-type": "text/html"})
check(r.status_code == 415, "only a video file is accepted")
r = c.post("/api/board-video", content=b"x" * 100, headers=H)
check(r.status_code == 400, "an empty recording is refused")
r = c.post("/api/board-video", content=VID, headers=H)
j = r.json()
check(r.status_code == 200 and j.get("job"), "a code's recording is accepted for the channel")
for _ in range(50):
    s = c.get("/api/board-video/" + j["job"]).json()
    if s.get("status") != "uploading": break
    asyncio.run(asyncio.sleep(0.05))
check(s.get("status") == "done" and s.get("youtube") == "https://www.youtube.com/watch?v=abc123", "it goes up on the channel and the link comes back")
check(len(fy.calls) == 1 and fy.calls[0][2] == "خريطة لبنان" and fy.calls[0][3] == "video/webm", "title from the question, sent as webm")
r2 = c.post("/api/board-video", content=VID, headers=H).json()
check(len(fy.calls) == 1 and r2.get("youtube"), "the same file again: not uploaded twice, the link comes back at once")
r = c.options("/api/board-video", headers={"Origin": "https://nabil-ai-tutor-preview.onrender.com", "Access-Control-Request-Method": "POST",
                                           "Access-Control-Request-Headers": "content-type,x-nabil-code-session,x-video-title"})
check(r.status_code == 200 and "x-video-title" in r.headers.get("access-control-allow-headers", "").lower(), "the platform page may send it (cross-site)")
print("ALL PASS" if ok else "SOME FAILED"); sys.exit(0 if ok else 1)
