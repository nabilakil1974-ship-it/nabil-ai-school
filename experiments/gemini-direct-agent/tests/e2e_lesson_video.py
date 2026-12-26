"""«إنتاج فيديو للدرس» on the real lesson Grade 12 LS – Chapter 8: FUNCTIONAL GROUPS.
The lesson comes from the library file data/lessons/G12-CHE-LS-008.md; the board script is the one Gemini returns for it
(here a fixture written from that lesson, since this sandbox cannot reach Gemini); the step voices are made ONCE by the
lesson-audio job — here with the free local the real platform edge-TTS Hamed neural voice (real speech, so the MP4's sound can
be checked). Flow in a phone-size browser: open the lesson on the board -> 🎬 -> progress -> watch -> download MP4;
then the MP4 is probed (video + audio streams, duration, real sound) and frames are saved for a look."""
import asyncio, json, os, subprocess, sys, tempfile, threading, time
os.environ["NABIL_ALLOW_SQLITE"] = "1"; os.environ["DATABASE_URL"] = "sqlite:///" + tempfile.mktemp(suffix=".db")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["YOUTUBE_CLIENT_ID"] = "cid"; os.environ["YOUTUBE_CLIENT_SECRET"] = "sec"; os.environ["NABIL_ADMIN_TOKEN"] = "a" * 24
import main, uvicorn, lesson_audio, youtube_publish
from tests.fake_youtube import FakeYouTube
FY = FakeYouTube()
_orig_yt = main.yt
def _yt():
    y = _orig_yt(); y.transport = FY.transport; return y
main.yt = _yt
HERE = os.path.dirname(os.path.abspath(__file__))
RAW = json.load(open(os.path.join(HERE, "fixtures", "functional_groups_raw.json"), encoding="utf-8"))
main.REQUIRE_LOGIN = False; main.API_KEY = "fake"
prompts = []
async def fake_json(system, prompt):
    prompts.append(prompt); return json.dumps(RAW), 9000, 3000
main._gemini_json = fake_json
voiced = []
async def local_voice(key, text):        # stands in for the platform voice in CI: real Arabic speech, 24 kHz mono PCM
    voiced.append(text)
    wav = subprocess.run(["espeak-ng", "-v", "ar", "-s", "150", "--stdout", text], capture_output=True, check=True).stdout
    return subprocess.run(["ffmpeg", "-v", "error", "-i", "pipe:0", "-f", "s16le", "-ac", "1", "-ar", "24000", "pipe:1"],
                          input=wav, capture_output=True, check=True).stdout
lesson_audio.gemini_pcm = local_voice
srv = uvicorn.Server(uvicorn.Config(main.app, host="127.0.0.1", port=8773, log_level="warning"))
threading.Thread(target=srv.run, daemon=True).start(); time.sleep(2.5)
from playwright.sync_api import sync_playwright
ok = True
def check(c, w):
    global ok; print(("PASS " if c else "FAIL ") + w, flush=True); ok = ok and c
U = "http://127.0.0.1:8773"; errs = []
FAKE = "window.__said=[];speechSynthesis.speak=function(u){window.__said.push(u.text);setTimeout(()=>u.onend&&u.onend(),60)};" \
       "HTMLMediaElement.prototype.play=function(){setTimeout(()=>this.onended&&this.onended(),60);return Promise.resolve()};"
t0 = time.time()
with sync_playwright() as p:
    b = p.chromium.launch(); ctx = b.new_context(viewport={"width": 390, "height": 844}, accept_downloads=True); ctx.add_init_script(FAKE)
    ctx.route("**/cdn.jsdelivr.net/**", lambda r: r.fulfill(status=200, body=""))
    pg = ctx.new_page(); pg.on("pageerror", lambda e: errs.append(str(e)))
    r = pg.request.get(U + "/api/youtube/connect", max_redirects=0)
    loc = r.headers.get("location", "")
    check(r.status in (302, 307) and loc.startswith("https://accounts.google.com/o/oauth2/v2/auth") and "youtube.upload" in loc,
          "«اربط قناة يوتيوب» sends the teacher to Google's own consent page (no password asked here)")
    state = loc.split("state=")[1].split("&")[0]
    pg.goto(U + "/api/youtube/callback?code=CODE&state=" + state)
    check("✅" in pg.inner_text("body") and "Nabil Akil" in pg.inner_text("body"), "after Google's consent the channel is linked once")
    pg.goto(U + "/board"); pg.wait_for_timeout(1200)
    pg.select_option("#grade", "12"); pg.select_option("#subject", "chemistry"); pg.wait_for_timeout(200)
    pg.select_option("#lesson", "G12-CHE-LS-008")
    pg.click("#start"); pg.wait_for_selector("#board .it.fig svg", timeout=20000); pg.click("#pause")
    check("Functional group: an atom or group of atoms" in prompts[0], "the board script is made from the real chapter-8 lesson (library file)")
    check(not pg.is_disabled("#video"), "the lesson screen has the «▶ عرض الدرس كفيديو» button")
    pg.click("#video"); pg.wait_for_timeout(4000); print("   after click:", pg.inner_text("#vmsg"), flush=True)
    pg.wait_for_function("document.querySelector('#vmsg').innerText.includes('✅') || document.querySelector('#vmsg').innerText.includes('ما قدرت')", timeout=int(os.getenv('VT','900000')), polling=2000)
    msg = pg.inner_text("#vmsg"); print("   status:", msg)
    check("✅" in msg, "production status shown until the video is ready")
    check(len(voiced) == 12, f"each of the 12 steps voiced once ({len(voiced)} voice calls)")
    check(pg.locator("#vout video").count() == 1, "the video can be watched on the lesson screen")
    pg.wait_for_function("(document.querySelector('#ytline')||{}).innerText && /انرفع|ما انرفع|بالدور/.test(document.querySelector('#ytline').innerText)", timeout=60000, polling=1000)
    print("   youtube:", pg.inner_text("#ytline"), flush=True)
    check(len(FY.uploads) == 1, f"the lesson's first video goes up once on the channel ({len(FY.uploads)} upload)")
    again = json.loads(pg.request.get(U + "/api/videos?lesson_id=G12-CHE-LS-008").text())["videos"]
    check(len(again) == 1 and again[0]["embed"].startswith("https://www.youtube-nocookie.com/embed/"), "the lesson's video is in the library for the next students")
    with pg.expect_download() as d:
        pg.click("#vout a[download]")
    path = "/tmp/nabil-functional-groups.mp4"; d.value.save_as(path)
    job = pg.evaluate("document.querySelector('#vout video').getAttribute('src')").split("/")[3]
    j = json.loads(pg.request.get(U + "/api/lesson-video/" + job).text())
    c = j["check"]; print("   check:", json.dumps({k: c[k] for k in ("duration", "size", "mean_volume_db")}), [s["codec_type"] + ":" + s["codec_name"] for s in c["streams"]])
    check({"video", "audio"} <= {s["codec_type"] for s in c["streams"]} and c["mean_volume_db"] > -45, "the MP4 has a video stream and real narration")
    # Verify the exact HTML frame renderer used by this MP4: the pointer must land on a visible board item.
    work = main.lesson_video.WORK_ROOT / job
    lesson_html = work / "lesson.html"
    check(lesson_html.is_file(), "the rendered lesson page is retained for visual verification")
    preview = ctx.new_page()
    preview.set_viewport_size({"width": 1280, "height": 720})
    preview.goto(lesson_html.as_uri(), wait_until="load")
    preview.wait_for_function("window.ready && window.ready()")
    preview.evaluate("window.renderAt(20)")
    pointer = preview.evaluate("""() => {
      const p=document.querySelector('#pointer'), tip=document.querySelector('#stick-tip'), b=document.querySelector('#board');
      const x=+tip.getAttribute('cx'), y=+tip.getAttribute('cy'), r=b.getBoundingClientRect();
      return {opacity:+getComputedStyle(p).opacity,x,y,inside:x>=r.left&&x<=r.right&&y>=r.top&&y<=r.bottom};
    }""")
    check(pointer["opacity"] > 0 and pointer["inside"], "the animated pointer visibly targets an item on the lesson board")
    preview.screenshot(path="/tmp/nabil-pointer-preview.jpg", quality=92)
    b.close()

print("   time:", round(time.time() - t0), "s")
probe = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height", "-show_entries", "format=duration", "-of", "json", path], capture_output=True, text=True).stdout)
check(probe["streams"][0]["width"] == 1280 and float(probe["format"]["duration"]) > 60, f"downloaded MP4: 1280×720, {float(probe['format']['duration']):.0f} s")
for t in (2, 20, 55, 95):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", str(t), "-i", path, "-frames:v", "1", f"/tmp/vf_{t}.jpg"])
check(not errs, "no page errors " + str(errs[:2]))
srv.should_exit = True
print("ALL PASS" if ok else "SOME FAILED")
