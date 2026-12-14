"""The platform's 🗣 opens the new Nabil in a floating panel (no login, guest device), Nabil is told what is on the
board and answers about it; Arabic goes to the natural voice route first, the phone's voice if it fails."""
import asyncio, json, os, sys, tempfile, threading, time
os.environ["NABIL_ALLOW_SQLITE"] = "1"; os.environ["DATABASE_URL"] = "sqlite:///" + tempfile.mktemp(suffix=".db")
sys.path.insert(0, "/home/claude/one-assistant/experiments/gemini-direct-agent")
import main, uvicorn
main.API_KEY = "fake"
BOARD = {}
async def screen(room):
    return BOARD.get(room, "")
main.nabil_tools.screen_context = screen
seen = []
class Chunk:
    def __init__(self, t): self.text = t; self.candidates = None; self.usage_metadata = None
class Models:
    async def generate_content_stream(self, **kw):
        msg = kw["contents"][-1].parts[0].text; seen.append(msg)
        board = "ethanol" if "ethanol" in msg else "nothing"
        async def g():
            for t in ["أكيد! ", f"على اللوح شايف {board}: هيدي مجموعة الهيدروكسيل OH. ", "**الطول** \\( \\text{5 cm} \\) و 3/4."]:
                await asyncio.sleep(0.05); yield Chunk(t)
        return g()
class Client:
    def __init__(self, **kw): self.aio = type("A", (), {"models": Models()})()
main.genai.Client = Client
srv = uvicorn.Server(uvicorn.Config(main.app, host="127.0.0.1", port=8768, log_level="warning"))
threading.Thread(target=srv.run, daemon=True).start(); time.sleep(2.5)
import subprocess
web = subprocess.Popen([sys.executable, "-m", "http.server", "5058"], cwd="/home/claude/nabil-digital-executive-agent/public", stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
time.sleep(1.5)
from playwright.sync_api import sync_playwright
ok = True
def check(c, w):
    global ok; print(("PASS " if c else "FAIL ") + w); ok = ok and c
posts = []
def on_screen(route):
    body = json.loads(route.request.post_data or "{}"); posts.append(body)
    BOARD[body.get("room", "")] = body.get("title", "") + " — " + body.get("text", "")
    route.fulfill(status=200, content_type="application/json", body='{"ok":true}')
ans = "**الكحول**\nمجموعة الهيدروكسيل على كربون مشبع. [[NOTE: OH مرتبطة بكربون كل روابطه أحادية، لذلك كحول وليس حمضاً]]\n[[DRAW:mol ethanol]]\nالكتلة المولية \\(M = 46\\) g/mol [[NOTE: 46 = 2×12 + 6×1 + 16 من C2H6O]]\nانتهى."
try:
    with sync_playwright() as p:
        b = p.chromium.launch(); ctx = b.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2)
        ctx.add_init_script("window.NABIL_VOICE_URL='http://127.0.0.1:8768';window.__ss=[];speechSynthesis.speak=function(u){window.__ss.push(u.text);setTimeout(()=>u.onend&&u.onend(),80)};"
                           "window.__srStarts=0;window.SpeechRecognition=window.webkitSpeechRecognition=class{start(){window.__srStarts++;setTimeout(()=>{this.onstart&&this.onstart();"
                           "this.onresult&&this.onresult({resultIndex:0,results:[Object.assign([{transcript:'ليش هون OH؟'}],{isFinal:true})]});this.onend&&this.onend()},200)}abort(){}stop(){}};")
        ctx.route("**/api/voice/screen*", on_screen)
        ctx.route("**/api/lesson-cache*", lambda r: r.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": True, "hit": True, "answer": ans, "summary": ""})))
        tts_calls = []
        ctx.route("**/api/tts*", lambda r: (tts_calls.append(r.request.url), r.fulfill(status=503, body="down")))
        errs = []
        pg = ctx.new_page(); pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto("http://localhost:5058/assistant.html"); pg.wait_for_timeout(2500)
        pg.fill("#q", "اشرح درس المجموعات الوظيفية"); pg.click("#send")
        pg.wait_for_selector("#hb ellipse:visible", timeout=20000); pg.wait_for_timeout(4000)
        pg.click("#conv")
        pg.wait_for_selector("#nl-panel iframe", timeout=5000)
        src = pg.get_attribute("#nl-panel iframe", "src")
        check(pg.locator("#hpin ellipse").count() > 0, "the drawing stays pinned in the lower part of the board")
        check("embed=1&room=nabil-live-" in src, "🗣 opens the new Nabil in the panel with this board's room")
        pg.wait_for_timeout(3000)
        room = src.split("room=")[1]
        check(any(x.get("room") == room and "ethanol" in x.get("text", "") for x in posts), "the board (with ethanol) is sent for this room")
        check(not any("2×12" in t or "NOTE" in t for t in pg.evaluate("window.__ss")), "and never spoken")
        check("NOTE" not in pg.inner_text("#hbt") and "2×12" not in pg.inner_text("#hbt"), "the hidden notes are not shown on the board")
        check(any("2×12 + 6×1 + 16" in x.get("text", "") for x in posts), "but they are sent with the board to the live Nabil")
        check(pg.evaluate("nabilLessonPaused()") is True, "the lesson is held while the live panel is open")
        fr = pg.frame_locator("#nl-panel iframe")
        fr.locator("#typed").wait_for(timeout=15000)
        check(not fr.locator("#loginVeil").is_visible(), "no login screen inside the board panel (guest device)")
        fr.locator("#typed").fill("شو هيدي يلّي عاللوح؟"); fr.locator("#send").click()
        fr.locator("text=على اللوح شايف ethanol").wait_for(timeout=15000)
        check(True, "Nabil answers about what is on the board")
        check(any("ethanol" in m for m in seen), "the board text reached the AI with the question")
        check(any("2×12 + 6×1 + 16" in m for m in seen), "and so did the hidden note on how 46 was found")
        pg.wait_for_timeout(2500)
        check(len(tts_calls) > 0 and "v=gemini" in tts_calls[0], "the whole answer goes to Gemini's voice first (one call)")
        check(any("v=rami" in u for u in tts_calls[1:]), "when Gemini's free share is used up, Rami reads it")
        check(pg.frame_locator("#nl-panel iframe").locator("#start").inner_text().strip() == "🎙 اسأل", "the panel has a press-and-ask button")
        frame = [f for f in pg.frames if "8768" in f.url][0]
        check(frame.evaluate("window.__ss.length") > 0, "and the phone's voice takes over when it fails")
        from urllib.parse import unquote
        spoken = " ".join(unquote(u.split("t=",1)[-1]) for u in tts_calls) + " ".join(frame.evaluate("window.__ss"))
        check("*" not in spoken and "\\" not in spoken and "/" not in spoken and "سنتيمتر" in spoken and "3 على 4" in spoken,
              "no stars, slashes or LaTeX are read; cm is said سنتيمتر and 3/4 «3 على 4»: " + spoken[-120:])
        frame.evaluate("parent.postMessage({nabil:'talk',on:false},'*')"); pg.wait_for_timeout(600)
        check(pg.evaluate("nabilLessonPaused()") is False, "when the questions are over the lesson goes on")
        n0 = len(seen); fr.locator("#start").click()
        pg.wait_for_function("nabilLessonPaused() === true", timeout=5000)
        check(True, "🎙 اسأل: pressing it holds the lesson and listens once")
        pg.wait_for_function("nabilLessonPaused() === false", timeout=20000)
        check(len(seen) == n0 + 1 and "ليش هون OH" in seen[-1], "the spoken question is answered, then the lesson goes on by itself")
        check(frame.evaluate("window.__srStarts") == 1 and fr.locator("#start").inner_text().strip() == "🎙 اسأل",
              "the microphone is not left open: it listens again only when pressed")
        pg.evaluate("window.nabilLessonHold(true)")
        frame.evaluate("parent.postMessage({nabil:'talk',on:true},'*')"); pg.wait_for_timeout(600)
        check(pg.evaluate("nabilLessonPaused()") is True, "and is held again when the pupil asks")
        pg.screenshot(path="/tmp/live_panel.png")
        check(not errs, "no page errors " + str(errs[:2]))
        b.close()
finally:
    web.terminate(); srv.should_exit = True
print("ALL PASS" if ok else "SOME FAILED")
