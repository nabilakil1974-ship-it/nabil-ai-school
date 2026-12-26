"""The teacher's whole exam cycle with a fake Gemini, in a phone-size browser:
make exam No. N (official style + marking scheme) -> print pages -> students fill their sheets -> crooked scan as one PDF ->
grading: QR, bubbles, handwriting marked against the scheme (unreadable -> teacher review) -> red-pen PDF, marks table,
the teacher edits a mark in quarters, CSV."""
import asyncio, json, os, sys, tempfile, threading, time
os.environ["NABIL_ALLOW_SQLITE"] = "1"; os.environ["DATABASE_URL"] = "sqlite:///" + tempfile.mktemp(suffix=".db")
os.environ["NABIL_ADMIN_TOKEN"] = "teacher-secret-123"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np, cv2, pymupdf
import main, library, uvicorn, exam_sheets as S
from tests.test_exam_omr import render, fill, scan

main.API_KEY = "fake"
EXAM = {"title": "الاشتقاق", "instructions": ["يسمح باستعمال الآلة الحاسبة."], "questions": [
  {"type": "mcq", "stem": "مشتق \\(x^2\\) هو", "options": ["\\(x\\)", "\\(2x\\)", "\\(x^2\\)", "\\(2\\)"], "key": "B", "marks": 1.5},
  {"type": "mcq", "stem": "مشتق الثابت", "options": ["1", "x", "0", "-1"], "key": "C", "marks": 1.5},
  {"type": "mcq", "stem": "\\((uv)'=\\)", "options": ["u'v'", "u'v+uv'", "u'v-uv'", "uv"], "key": "B", "marks": 1},
  {"type": "written", "label": "تمرين 1", "stem": "احسب مشتق \\(f(x)=3x^2+2x\\).", "answer": "f'(x)=6x+2", "marks": 4,
   "scheme": [{"point": "6x", "marks": 2}, {"point": "+2", "marks": 2}]},
  {"type": "written", "label": "تمرين 2", "stem": "ادرس تغيرات \\(g(x)=x^2-4x\\).", "answer": "g'(x)=2x-4 ...", "marks": 12,
   "scheme": [{"point": "g'(x)=2x-4", "marks": 3}, {"point": "إشارة g'", "marks": 3}, {"point": "جدول التغيرات", "marks": 4}, {"point": "القيمة الصغرى -4", "marks": 2}]}]}
calls = {"json": 0, "vision": 0}
LAST_PROMPT = [""]
async def fake_json(system, prompt):
    calls["json"] += 1; LAST_PROMPT[0] = prompt
    return json.dumps(EXAM), 2000, 3000
async def fake_vision(system, parts):
    calls["vision"] += 1
    ids = [p.split("===")[1].split("—")[0].strip() for p in parts if isinstance(p, str) and "===" in p]
    ans = [{"id": i, "readable": i == "w1", "mark": 2.75 if i == "w1" else None, "note": "نسي +2 جزئياً" if i == "w1" else "الخط غير مقروء"} for i in ids]
    return json.dumps({"answers": ans}), 1000, 200
main._gemini_json = fake_json
main._gemini_vision = fake_vision
async def source(i): return {"lesson": library.lesson(i), "kind": "title", "text": "", "figs": {}}
library.source = source

srv = uvicorn.Server(uvicorn.Config(main.app, host="127.0.0.1", port=8769, log_level="warning"))
threading.Thread(target=srv.run, daemon=True).start(); time.sleep(2.5)
from playwright.sync_api import sync_playwright
ok = True
def check(c, w):
    global ok; print(("PASS " if c else "FAIL ") + w); ok = ok and c
U = "http://127.0.0.1:8769"
errs = []
with sync_playwright() as p:
    b = p.chromium.launch(); ctx = b.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2); ctx.route("**/cdn.jsdelivr.net/**", lambda r: r.fulfill(status=200, body="")); pg = ctx.new_page()
    pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.goto(U + "/teacher")
    check(pg.locator("#tok").count() == 0, "the exams page opens with no code")
    pg.wait_for_selector("#goMake")
    pg.click("#goMake"); pg.select_option("#grade", "12"); pg.wait_for_timeout(200)
    pg.select_option("#subject", "math"); pg.wait_for_timeout(200)
    pg.locator("#lessons input").nth(0).check(); pg.locator("#lessons input").nth(1).check()
    pg.select_option("#diff", "hard"); pg.fill("#klass", "الثالث ثانوي أ")
    pg.fill("#studs", "15 محمد عمر\n2 سارة حسن\n3 علي")
    check(pg.input_value("#sheet") == "lined", "the default answer sheet is one ruled sheet for everybody (front/back)")
    pg.select_option("#sheet", "boxes")                       # this first exam: a personal sheet with a box per exercise
    pg.click("#doMake"); pg.wait_for_selector("#mm .links", timeout=20000)
    txt = pg.inner_text("#mm")
    check("مسابقة رقم 1" in txt, "exam No. 1 made, with print links")
    pg.screenshot(path="/tmp/teacher_make.png")
    links = pg.eval_on_selector_all("#mm .links a", "e=>e.map(a=>a.getAttribute('href'))")
    paper = ctx.new_page(); paper.goto(U + links[0]); 
    check("اختر الإجابة الصحيحة" in paper.inner_text("body") and "تمرين 2" in paper.inner_text("body"), "the question paper prints (official layout)")
    paper.goto(U + links[1]); check("أسس التصحيح" in paper.inner_text("body") and "جدول التغيرات" in paper.inner_text("body"), "the marking scheme prints")
    paper.goto(U + links[2]); n_sheets = paper.locator(".pg").count()
    check(n_sheets >= 3, f"one answer sheet per student ({n_sheets} pages)")
    paper.goto(U + links[0].replace("k=", "k=wrong")); check("غير صالح" in paper.inner_text("body"), "print links need their key")
    paper.close()
    wl = [h for h in links if "/word" in h]
    r = pg.request.get(U + wl[0]); open("/tmp/exam-paper.docx", "wb").write(r.body())
    import docx; d = docx.Document("/tmp/exam-paper.docx"); txt = "\n".join(p.text for p in d.paragraphs)
    check(r.ok and "x²" in txt and "تمرين 2" in txt and "\\(" not in txt, "the exam downloads as a Word file the teacher can edit (formulas as text: x²)")
    r = pg.request.get(U + wl[1]); d = docx.Document(__import__("io").BytesIO(r.body()))
    check("جدول التغيرات" in "\n".join(p.text for p in d.paragraphs), "and the marking scheme too")
    pg.select_option("#subject", "physics"); pg.wait_for_timeout(200)
    pg.fill("#custom", "قانون نيوتن الثاني"); pg.fill("#studs", "")
    pg.select_option("#sheet", "lined")
    pg.click("#doMake"); pg.wait_for_function("document.querySelector('#mm').innerText.includes('مسابقة رقم 2')", timeout=20000)
    check(main.exam_store().get(2)["layout"].get("kind") == "lined", "exam No. 2 comes with the ruled front/back sheet")
    sh = pg.request.get(U + [h for h in pg.eval_on_selector_all("#mm .links a", "e=>e.map(a=>a.getAttribute('href'))") if "/sheets" in h][0]).text()
    check(sh.count('class="sheet"') == 2 and "وجه وقفا" in sh, "its print page is one sheet (front and back) to copy for the class")
    check(main.exam_store().get(2)["meta"]["lessons"] == ["قانون نيوتن الثاني"] and "الفيزياء" in main.exam_store().get(2)["meta"]["subject"],
          "a lesson that is not in our list (physics, typed by the teacher) makes exam No. 2")
    check("CRDP" in LAST_PROMPT[0] and "قانون نيوتن الثاني" in LAST_PROMPT[0], "and is written from the official curriculum for that lesson")
    # the students fill their sheets; one scanned PDF for the class
    ex = main.exam_store().get(1); lay = ex["layout"]; exam = {**ex["exam"], "id": "1", "title": ex["title"]}
    imgs = []
    for k, st in enumerate(ex["students"]):
        pages = [render(S.page_svg(exam, lay, st, i + 1)) for i in range(len(lay["pages"]))]
        bb = lay["mcq"]
        fill(pages[0], bb[0]["x"][1], bb[0]["y"] + 10)                       # q1 B right
        fill(pages[0], bb[1]["x"][2 if k == 0 else 0], bb[1]["y"] + 10)      # q2 C right for Mohammad
        for pi, pl in enumerate(lay["pages"]):
            for bx in pl["boxes"]:
                cv2.putText(pages[pi], "f'(x) = 6x" if bx["qid"] == "w1" else "g'(x)=2x-4 ...", (bx["x"] + 50, bx["y"] + 90), cv2.FONT_HERSHEY_SCRIPT_SIMPLEX, 1.5, 40, 3)
        imgs += pages
    pdf = scan(imgs)
    pg.click("#goGrade"); pg.select_option("#gex", "1")
    pg.set_input_files("#file", files=[{"name": "class.pdf", "mimeType": "application/pdf", "buffer": pdf}])
    pg.click("#doGrade")
    try: pg.wait_for_selector("#res table", timeout=60000)
    except Exception: print("GM:", pg.evaluate("[document.querySelector('#gm').textContent, document.querySelector('#gex').value, document.querySelector('#gradeBox').hidden, document.querySelector('#file').files.length]")); raise
    rows = pg.locator("#res table tr").count() - 1
    print("   notes:", pg.eval_on_selector_all("#res td[title]", "e=>e.map(t=>t.title+'|'+t.className)"), pg.inner_text("#gm"))
    check(rows == 3, "all three students graded from one PDF")
    mo = pg.locator("#res table tr", has_text="محمد عمر"); first = mo.inner_text()
    check("5.75/20" in first, "Mohammad: 1.5 + 1.5 + 0 (q3 blank) + 2.75 handwriting = 5.75, exercise 2 left for the teacher")
    print("   row:", first.replace("\t", " | "))
    check(pg.locator("#res td.rv").count() >= 3, "unreadable handwriting is flagged for the teacher, not guessed")
    inp = mo.locator('input[data-q="w2"]'); inp.fill("9.75"); inp.dispatch_event("change"); pg.wait_for_timeout(1500)
    first2 = pg.locator("#res table tr", has_text="محمد عمر").inner_text()
    check("15.5/20" in first2, "the teacher's mark (9.75, in quarters) updates the total to 15.5")
    print("   after:", first2.replace("\t", " | "))
    pg.screenshot(path="/tmp/teacher_grade.png", full_page=True)
    hrefs = pg.eval_on_selector_all("#res .links a", "e=>e.map(a=>a.getAttribute('href'))")
    r = pg.request.get(U + hrefs[0]); check(r.ok and r.body()[:5] == b"%PDF-", "red-pen PDF of the graded sheets")
    open("/tmp/graded.pdf", "wb").write(r.body())
    r = pg.request.get(U + hrefs[1]); check(r.ok and "محمد عمر" in r.text(), "marks list (CSV)")
    other = b.new_context().new_page(); other.goto(U + "/teacher"); other.wait_for_timeout(1500)
    check("مسابقة رقم 1" not in other.inner_text("#list"), "another teacher's device does not see these exams")
    r = other.request.get(U + "/api/exams/1", headers={"X-Nabil-Teacher": "0" * 32}); check(r.status == 404, "nor open them by number")
    b.close()
check(not errs, "no page errors " + str(errs[:2]))
check(calls["vision"] == 3, f"one handwriting call per student ({calls['vision']})")
srv.should_exit = True
print("ALL PASS" if ok else "SOME FAILED")
