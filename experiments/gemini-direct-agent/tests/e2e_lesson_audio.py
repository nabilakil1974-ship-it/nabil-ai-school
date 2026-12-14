"""Gemini reads a lesson once and the board plays it: the admin generates the voice of a grade-9 maths lesson on
/voice-lessons (fake Gemini TTS, no network), compares Gemini and Rami per step; then a student opens the same lesson
on the board and each step plays its saved Gemini audio (Rami only where none is saved)."""
import asyncio, json, math, os, struct, sys, tempfile, threading, time
os.environ["NABIL_ALLOW_SQLITE"] = "1"; os.environ["DATABASE_URL"] = "sqlite:///" + tempfile.mktemp(suffix=".db")
os.environ["NABIL_ADMIN_TOKEN"] = "admin-secret-123"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import main, library, uvicorn, lesson_audio, auth_routes
main.REQUIRE_LOGIN = False; main.API_KEY = "fake"; auth_routes.ADMIN_TOKEN = "admin-secret-123"
SCRIPT = {"title": "Real numbers", "goals": ["Know the sets of numbers"], "sections": [
  {"heading": "Sets", "steps": [{"board": [{"k": "t", "text": "ℕ ⊂ ℤ ⊂ ℚ ⊂ ℝ"}], "say": "اليوم منتعرّف على مجموعات الأعداد."},
                                {"board": [{"k": "f", "latex": "\\frac{3}{4} \\in \\mathbb{Q}"}], "say": "الكسر \\(\\frac{3}{4}\\) عدد نسبي."}],
   "check": {"question": "Is 0.5 rational?", "answers": ["yes"], "explain": "1/2"}},
  {"heading": "Roots", "steps": [{"board": [{"k": "f", "latex": "\\sqrt{2}"}], "say": "جذر اتنين مش نسبي."}],
   "check": {"question": "Is √2 rational?", "answers": ["no"], "explain": "irrational"}}], "summary": ["ℝ"]}
async def fake_json(system, prompt): return json.dumps(SCRIPT), 1000, 2000
main._gemini_json = fake_json
async def source(i): return {"lesson": library.lesson(i), "kind": "title", "text": "", "figs": {}}
library.source = source
said = []
async def fake_pcm(key, text):
    said.append(text); await asyncio.sleep(0.05)
    return b"".join(struct.pack("<h", int(6000 * math.sin(2 * math.pi * 330 * i / 24000))) for i in range(12000))
lesson_audio.gemini_pcm = fake_pcm
srv = uvicorn.Server(uvicorn.Config(main.app, host="127.0.0.1", port=8771, log_level="warning"))
threading.Thread(target=srv.run, daemon=True).start(); time.sleep(2.5)
from playwright.sync_api import sync_playwright
ok = True
def check(c, w):
    global ok; print(("PASS " if c else "FAIL ") + w); ok = ok and c
U = "http://127.0.0.1:8771"; errs = []
FAKE = "try{sessionStorage.setItem('nabil.admin','wrong-old-code')}catch(e){};window.__said=[];speechSynthesis.speak=function(u){window.__said.push(u.text);setTimeout(()=>u.onend&&u.onend(),120)};" \
       "window.__played=[];HTMLMediaElement.prototype.play=function(){window.__played.push(this.src);setTimeout(()=>this.onended&&this.onended(),150);return Promise.resolve()};"
with sync_playwright() as p:
    b = p.chromium.launch(); ctx = b.new_context(viewport={"width": 390, "height": 844}); ctx.add_init_script(FAKE)
    la = []
    ctx.on("response", lambda r: la.append((r.url, r.status)) if "/api/lesson-audio/" in r.url else None)
    ctx.route("**/api/tts*", lambda r: r.fulfill(status=200, content_type="audio/mpeg", body=b"\xff\xfb" + b"\0" * 2000))
    pg = ctx.new_page(); pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.goto(U + "/voice-lessons"); check(pg.locator("#tok").count() == 0, "the voice page opens with no code")
    pg.wait_for_function("document.querySelector('#lesson').options.length > 3")
    first = pg.eval_on_selector("#lesson", "e=>e.options[0].value")
    check(first == "g09-math-en-01", "grade 9 maths lessons listed, the first one selected (" + first + ")")
    pg.click("#make"); pg.wait_for_function("document.querySelector('#msg').innerText.includes('خلص')", timeout=30000)
    check(len(said) == 3 and "3 على 4" in said[1] and "\\" not in "".join(said), "each step read once by Gemini, in spoken words: " + said[1])
    pg.locator("button.g").nth(1).click(); pg.wait_for_timeout(600)
    pg.locator("button.r").nth(1).click(); pg.wait_for_timeout(600)
    check(len(pg.evaluate("window.__played")) == 2, "Gemini and Rami can be compared step by step")
    pg.screenshot(path="/tmp/voice_lessons.png", full_page=True)
    pg.click("#make"); pg.wait_for_timeout(1500)
    check(len(said) == 3, "pressing again makes nothing twice (no extra use of the free limit)")
    pg.click("#all"); pg.wait_for_function("document.querySelector('#allmsg').innerText.includes('✅')", timeout=90000)
    check("53 درس" in pg.inner_text("#allmsg"), "one button makes the voice of every grade 9 and grade 12 maths lesson: " + pg.inner_text("#allmsg"))
    st = pg.context.new_page(); st.on("pageerror", lambda e: errs.append(str(e)))
    st.goto(U + "/board"); st.wait_for_timeout(1200)
    st.select_option("#grade", "9"); st.select_option("#subject", "math"); st.wait_for_timeout(200); st.select_option("#lesson", first)
    st.click("#start"); st.wait_for_function("document.querySelectorAll('[data-at]').length >= 2", timeout=15000); st.wait_for_timeout(1500)
    ok_la = [u for u, s in la if s == 200 and "/g09-math-en-01/" in u]
    check(len(ok_la) >= 2, f"the board plays the saved Gemini audio for the steps ({len(ok_la)} played)")
    check(not any("مجموعات الأعداد" in t for t in st.evaluate("window.__said")), "and does not read those steps again with another voice")
    b.close()
check(not errs, "no page errors " + str(errs[:2]))
srv.should_exit = True
print("ALL PASS" if ok else "SOME FAILED")
