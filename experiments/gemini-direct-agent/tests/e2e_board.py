"""Browser test of the lesson board with a fake Gemini (no network, no cost):
choose a lesson -> Nabil writes and speaks step by step -> the student interrupts with a question -> answer streams ->
Nabil returns to the same step -> "ما فهمت" inserts simpler steps -> the check question is graded.
Run: python3 tests/e2e_board.py   (needs playwright + chromium)"""
import asyncio, json, os, sys, tempfile, threading, time
os.environ["NABIL_ALLOW_SQLITE"] = "1"
os.environ["DATABASE_URL"] = "sqlite:///" + tempfile.mktemp(suffix=".db")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import main, library, uvicorn

main.REQUIRE_LOGIN = False
main.API_KEY = "fake"
SCRIPT = {"title": "Functional groups", "goals": ["Recognise the main functional groups"], "sections": [
  {"heading": "What is a functional group?", "steps": [
     {"board": [{"k": "t", "text": "Functional group: the atom or group of atoms that gives a family its properties."}], "say": "المجموعة الوظيفية هي يلّي بتعطي العيلة خصائصها."},
     {"board": [{"k": "f", "latex": "C_2H_6O"}, {"k": "fig", "fig": {"kind": "molecule", "smiles": "CCO", "name": "ethanol"}}], "say": "هيدا الإيثانول، وفيه مجموعة هيدروكسيل.", "why": "لأنو الـ OH مربوط بكربون مشبع، فهو كحول مش حمض؛ و C2H6O = 2 كربون + 6 هيدروجين + أوكسجين واحد."},
     {"board": [{"k": "t", "text": "Same formula, different arrangement → different family."}], "say": "نفس الصيغة، ترتيب مختلف، عيلة مختلفة."}],
   "check": {"question": "Which group is in CH3OH?", "answers": ["alcohol", "hydroxyl"], "explain": "OH on a saturated carbon"}},
  {"heading": "Esters", "steps": [{"board": [{"k": "f", "latex": "R-COO-R'"}], "say": "الإستر فيه كربونيل وأوكسجين."}],
   "check": {"question": "How many carbon atoms are in ethanoic acid?", "answers": ["2"], "explain": "CH3COOH"}}],
  "summary": ["R–OH: alcohol", "R–COO–R′: ester"]}
calls = []
async def fake_json(system, prompt):
    calls.append("LESSON" if "LIBRARY LESSON" in prompt else prompt[:40])
    if "did not understand" in prompt:
        return json.dumps({"steps": [{"board": [{"k": "t", "text": "Simpler: think of OH as a little flag on the chain."}], "say": "بطريقة أبسط: الـ OH متل علم صغير عالسلسلة."}]}), 100, 100
    if "Student's answer" in prompt:
        return json.dumps({"correct": False, "feedback": "قريب، بس انتبه للـ OH."}), 50, 50
    return json.dumps(SCRIPT), 1000, 2000
main._gemini_json = fake_json

async def source(lesson_id):
    return {"lesson": library.lesson(lesson_id), "kind": "title", "text": "", "figs": {}}
library.source = source

class Chunk:
    def __init__(self, t): self.text = t; self.candidates = None; self.usage_metadata = None
class FakeModels:
    async def generate_content_stream(self, **kw):
        msg = kw["contents"][-1].parts[0].text
        assert "الطالب في حصة على لوح" in msg, "the lesson step must travel with the question"
        async def gen():
            for t in ["سؤال حلو! ", "الهيدروكسيل هو OH. ", "منرجع للحصة."]:
                await asyncio.sleep(0.05); yield Chunk(t)
        return gen()
class FakeClient:
    def __init__(self, **kw): self.aio = type("A", (), {"models": FakeModels()})()
main.genai.Client = FakeClient
async def no_screen(room): return ""
main.nabil_tools.screen_context = no_screen

server = uvicorn.Server(uvicorn.Config(main.app, host="127.0.0.1", port=8765, log_level="warning"))
threading.Thread(target=server.run, daemon=True).start()
time.sleep(2.5)

from playwright.sync_api import sync_playwright
FAKE_SPEECH = """window.__said=[];const S=window.speechSynthesis;S.speak=function(u){window.__said.push(u.text);setTimeout(()=>{u.onend&&u.onend()},250)};S.cancel=function(){};"""
ok = True
def check(cond, what):
    global ok; print(("PASS " if cond else "FAIL ") + what); ok = ok and cond
errs = []
with sync_playwright() as p:
    b = p.chromium.launch(); pg = b.new_page(viewport={"width": 390, "height": 844}, device_scale_factor=2)
    pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.add_init_script(FAKE_SPEECH)
    chat_calls = []; pg.on("request", lambda r: chat_calls.append(r.url) if "/api/chat/stream" in r.url else None)
    pg.goto("http://127.0.0.1:8765/board"); pg.wait_for_timeout(1500)
    pg.select_option("#grade", "12"); pg.select_option("#subject", "chemistry"); pg.wait_for_timeout(200)
    check(pg.eval_on_selector("#lesson", "e=>e.options.length") > 3, "library lists grade-12 chemistry lessons")
    pg.click("#start")
    pg.wait_for_selector("#board .it.fig svg", timeout=15000)
    check(True, "Nabil writes on the board, and the ethanol figure (drawn by RDKit) appears")
    pg.screenshot(path="/tmp/e2e_1.png")
    # interrupt while he is teaching the second step
    pg.fill("#q", "شو يعني هيدروكسيل؟"); pg.click("#ask button[type=submit]")
    pg.wait_for_selector(".card.qa .ans:has-text('الهيدروكسيل هو OH')", timeout=10000)
    check(True, "the question is answered on the board, streamed, with the lesson step as context")
    pg.screenshot(path="/tmp/e2e_2.png")
    pg.wait_for_function("window.__said.slice(-1)[0] && window.__said.slice(-1)[0].includes('الإيثانول')", timeout=15000)
    check(True, "after the answer Nabil goes back and repeats the same step (ethanol)")
    nq = len(chat_calls)
    pg.fill("#q", "ليش هيك؟"); pg.click("#ask button[type=submit]")
    pg.wait_for_selector(".card.qa .ans:has-text('مربوط بكربون مشبع')", timeout=8000)
    check(len(chat_calls) == nq, "«ليش؟» is answered from the hidden note written with the lesson — no new question to Gemini")
    pg.wait_for_function("window.__said.slice(-1)[0] && window.__said.slice(-1)[0].includes('الإيثانول')", timeout=15000)
    n_steps = pg.eval_on_selector_all("[data-at]", "e=>e.length")
    pg.click("#lost")
    pg.wait_for_selector("#board .it:has-text('Simpler')", timeout=10000)
    check(True, "«ما فهمت» puts a simpler explanation right after that step")
    pg.wait_for_selector(".card.check input", timeout=20000)
    check(True, "after the section, the student's turn: a check question")
    pg.fill(".card.check input", "Alcohol"); pg.click(".card.check button[type=submit]")
    pg.wait_for_selector(".card.check .fb.ok", timeout=10000)
    check(True, "a right answer is accepted for free (local match)")
    pg.wait_for_selector("h3[data-sec='1']", timeout=15000)
    check(True, "and the lesson moves on to the next section")
    pg.wait_for_selector(".card.check[data-sec='1'] input", timeout=20000)
    pg.fill(".card.check[data-sec='1'] input", "three"); pg.click(".card.check[data-sec='1'] button[type=submit]")
    pg.wait_for_selector(".card.check[data-sec='1'] .fb.no", timeout=10000)
    check("قريب" in pg.inner_text(".card.check[data-sec='1'] .fb"), "a wrong free answer is judged (AI) and explained")
    pg.screenshot(path="/tmp/e2e_3.png", full_page=False)
    b.close()
check(not errs, "no page errors " + str(errs[:2]))
check(sum(1 for c in calls if c == "LESSON") == 1, "the lesson script was prepared once")
server.should_exit = True
print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
