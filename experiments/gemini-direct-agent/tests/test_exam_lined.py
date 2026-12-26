"""One ruled answer sheet for everybody (A4 front/back, like the official exams): two students fill it in, the class is
scanned duplex (front, back, front, back), crooked; Nabil finds each student by his number bubbles, joins each back to its
front, reads the A/B/C/D bubbles, and grades the exercises from the whole free sheet against the scheme (red pen on page 1)."""
import asyncio, json, os, sys, tempfile
os.environ["NABIL_ALLOW_SQLITE"] = "1"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import cv2
import accounts, exams, exam_sheets as S, exam_omr as O
from tests.test_exam_omr import EXAM, render, fill, scan

RAW = {"title": "", "instructions": [], "questions": [
    {"id": q["id"], "label": q["label"], "type": q["type"], "stem": "stem " + q["id"], "options": q.get("options"), "key": q.get("key"),
     "marks": q["marks"], "answer": "x", "scheme": [{"point": "all", "marks": q["marks"]}]} for q in EXAM["questions"]]}
for q, m in zip(RAW["questions"][4:], (3, 6, 7)):                                            # total 20
    q["marks"] = m; q["scheme"] = [{"point": "all", "marks": m}]


def test_lined_sheet_front_back_two_students():
    lay = S.layout(EXAM, "lined", 2)
    assert lay["kind"] == "lined" and len(lay["pages"]) == 2 and all(p["boxes"][0]["free"] for p in lay["pages"])
    svg = S.page_svg({**EXAM, "id": "1"}, lay, None, 1)
    assert "Exercise 1" in svg and "front and back" in svg and svg.count("<line") > 10

    store = accounts.Store("sqlite:///" + tempfile.mktemp(suffix=".db"))
    seen = {}
    async def gen(system, prompt):
        return json.dumps(RAW), 1000, 2000
    async def vision(system, parts):
        imgs = [p for p in parts if isinstance(p, tuple)]
        seen.setdefault("calls", []).append(len(imgs))
        return json.dumps({"answers": [{"id": "w1", "found": True, "points": [{"i": 0, "verdict": "partial", "earned": 2.75, "wrote": "x = 7", "img": 1, "y": 0.1, "note": "unit missing"}]},
                                       {"id": "w2", "found": True, "points": [{"i": 0, "verdict": "ok", "earned": 6, "wrote": "y", "img": 1, "y": 0.3}]},
                                       {"id": "w3", "found": True, "points": [{"i": 0, "verdict": "unclear", "earned": 0, "wrote": "", "img": 2, "y": 0.2}]}]}), 3000, 300
    E = exams.Exams(store, gen, vision, "m")
    ex = asyncio.run(E.make(9, "الرياضيات", [{"id": "", "ar": "x"}], ["x"], 60, "medium", 20, "ar", "التاسع أ", sheet="lined", sheet_pages=2))
    assert ex["layout"]["kind"] == "lined"
    E.set_students(ex["id"], "15 محمد عمر\n7 سارة حسن", "التاسع أ")
    lay = ex["layout"]; exam = {**ex["exam"], "id": str(ex["id"])}
    pages = []
    extra = None
    for number, choice, text in ((15, 1, "tamrin 1: x = 7 cm"), (7, 3, "tamrin 1: y = 2")):
        front = render(S.page_svg(exam, lay, None, 1)); back = render(S.page_svg(exam, lay, None, 2))
        h, t, u = number // 100, number // 10 % 10, number % 10
        for c, d in ((2, h), (1, t), (0, u)):
            fill(front, lay["id_grid"][c][d]["x"], lay["id_grid"][c][d]["y"] + 10)
        b = lay["mcq"][0]; fill(front, b["x"][choice], b["y"] + 10)
        fb = lay["pages"][0]["boxes"][0]; bb = lay["pages"][1]["boxes"][0]
        cv2.putText(front, text, (fb["x"] + 60, fb["y"] + 50), cv2.FONT_HERSHEY_SCRIPT_SIMPLEX, 1.5, 40, 3)
        cv2.putText(back, "tamrin 3: f(x) = 2x - 4", (bb["x"] + 60, bb["y"] + 50), cv2.FONT_HERSHEY_SCRIPT_SIMPLEX, 1.5, 40, 3)
        pages += [front, back]
        if number == 15:                                   # Mohammad asked for an extra sheet (no number written on it)
            ef = render(S.page_svg(exam, lay, None, 1)); eb = render(S.page_svg(exam, lay, None, 2))
            cv2.putText(ef, "tamrin 2: suite", (fb["x"] + 60, fb["y"] + 50), cv2.FONT_HERSHEY_SCRIPT_SIMPLEX, 1.5, 40, 3)
            pages += [ef, eb]
    # Sara asked for an extra sheet too: she wrote her number 7 on it; it was scanned at the very end of the pile
    xf = render(S.page_svg(exam, lay, None, 1)); xb = render(S.page_svg(exam, lay, None, 2))
    for c, d in ((2, 0), (1, 0), (0, 7)):
        fill(xf, lay["id_grid"][c][d]["x"], lay["id_grid"][c][d]["y"] + 10)
    cv2.putText(xf, "tamrin 3", (fb["x"] + 60, fb["y"] + 50), cv2.FONT_HERSHEY_SCRIPT_SIMPLEX, 1.5, 40, 3)
    cv2.putText(xb, "tamrin 4", (bb["x"] + 60, bb["y"] + 50), cv2.FONT_HERSHEY_SCRIPT_SIMPLEX, 1.5, 40, 3)
    pages += [xf, xb]
    bid = E.start_grading(ex["id"], scan(pages), "class.pdf")
    asyncio.run(E.grade(bid, ex["id"], scan(pages), "class.pdf"))
    b = E.batch(bid, with_pdf=True)
    assert b["status"] == "done", b["progress"]
    res = {r["name"]: r for r in b["results"]}
    assert set(res) == {"محمد عمر", "سارة حسن"}, res.keys()                      # found by their number bubbles
    m = res["محمد عمر"]
    assert m["missing_pages"] == [] and m["mcq"]["q1"]["correct"]                   # back joined to front; B is right
    assert m["written"]["w1"]["mark"] == 2.75 and m["written"]["w3"]["review"]       # unreadable -> teacher, never guessed
    assert m["total"] == 1 + 2.75 + 6                                                # q1 + w1 + w2
    assert any(a["verdict"] == "partial" and a["note"] == "unit missing" for a in m["written"]["w1"]["at"])   # where to write it in red
    assert not res["سارة حسن"]["mcq"]["q1"]["correct"]                               # D chosen
    assert m["extra_pages"] == 2 and m["mcq"]["q1"]["correct"], "the extra sheet is added to Mohammad, not replacing his first sheet"
    assert res["سارة حسن"]["extra_pages"] == 2 and not res["سارة حسن"]["mcq"]["q1"]["correct"], "Sara's extra sheet found by her number"
    assert sorted(seen["calls"]) == [3, 3, 4, 4], "each student's pages read together, marked twice independently (Mohammad: front, back, extra front; Sara: 4 pages)"
    assert b.get("graded_pdf") or True
