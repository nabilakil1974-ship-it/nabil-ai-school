import asyncio, json, tempfile
import accounts, exams, exam_word
from tests.test_exam_lined import RAW

IMPORTED = {"title": "Teacher test", "total": 20, "questions": [
    {"type": "mcq", "label": "1", "stem": "2+2?", "options": ["3", "4", "5", "6"], "key": "B", "marks": 2},
    {"type": "written", "label": "Exercise 1", "stem": "Solve", "parts": [{"label": "a", "text": "x+1=3"}],
     "answer": "x=2", "scheme": [{"point": "x=2", "marks": 8}]},
    {"type": "written", "label": "Exercise 2", "stem": "Prove", "parts": [], "answer": "", "scheme": [{"point": "proof", "marks": 10}]}]}


def _store():
    return accounts.Store("sqlite:///" + tempfile.mktemp(suffix=".db"))


def test_import_word_round_trip_saved_with_number():
    seen = {}
    async def gen(system, prompt):
        return json.dumps(RAW), 1, 1
    async def vision(system, parts):
        seen["parts"] = parts
        return json.dumps(IMPORTED), 1, 1
    E = exams.Exams(_store(), gen, vision, "m")
    mine = asyncio.run(E.make(9, "الرياضيات", [{"id": "", "ar": "x"}], ["x"], 60, "medium", 20, "en"))
    docx = exam_word.paper_docx(mine)                       # the teacher's Word file (edited or not)
    ex = asyncio.run(E.import_exam(("", docx, "my exam.docx"), ("", exam_word.scheme_docx(mine), "scheme.docx"), 7, "الرياضيات", "en", "7B"))
    assert any(isinstance(p, str) and len(p) > 200 and "Mathematics" not in p and "\n" in p for p in seen["parts"])     # Word read as text
    assert ex["meta"]["external"] and not ex["meta"]["scheme_by_nabil"]
    assert [q["type"] for q in ex["exam"]["questions"]] == ["mcq", "written", "written"]
    assert sum(q["marks"] for q in ex["exam"]["questions"]) == 20
    assert ex["layout"]["kind"] == "lined" and ex["layout"]["mcq"]
    assert ex["id"] in [e["id"] for e in E.list()] and "(خارجية)" in ex["title"]


def test_import_pdf_without_scheme():
    async def vision(system, parts):
        assert ("application/pdf", b"%PDF-1.4 x") in parts
        return json.dumps({**IMPORTED, "scheme_written_by_nabil": True}), 1, 1
    E = exams.Exams(_store(), None, vision, "m")
    ex = asyncio.run(E.import_exam(("application/pdf", b"%PDF-1.4 x", "p.pdf"), None, 8, "التاريخ", "ar"))
    assert ex["meta"]["scheme_by_nabil"]


def test_import_unreadable():
    async def vision(system, parts):
        return json.dumps({"questions": []}), 1, 1
    E = exams.Exams(_store(), None, vision, "m")
    try:
        asyncio.run(E.import_exam(("image/png", b"x", "a.png"), None, 8, "التاريخ"))
        assert False
    except exams.ExamError as e:
        assert "ما قدرت إقرا" in str(e)


def test_import_several_phone_photos_no_scheme():
    got = {}
    async def vision(system, parts):
        got["imgs"] = [p for p in parts if isinstance(p, tuple)]
        got["head"] = parts[0]
        return json.dumps({**IMPORTED, "scheme_written_by_nabil": True}), 1, 1
    E = exams.Exams(_store(), None, vision, "m")
    ex = asyncio.run(E.import_exam([("image/jpeg", b"1", "a.jpg"), ("image/jpeg", b"2", "b.jpg"), ("image/jpeg", b"3", "c.jpg")], None, 9, "الفيزياء"))
    assert len(got["imgs"]) == 3 and "3 pages" in got["head"] and ex["meta"]["scheme_by_nabil"]


def test_unclear_photo_not_saved_with_advice():
    async def vision(system, parts):
        return json.dumps({"unclear": ["تمرين 2 الفرع ب مش واضح"], "advice": "صوّر الصفحة 2 بضو أقوى", "questions": []}), 1, 1
    E = exams.Exams(_store(), None, vision, "m")
    try:
        asyncio.run(E.import_exam(("image/jpeg", b"x", "a.jpg"), None, 9, "الفيزياء"))
        assert False
    except exams.ExamError as e:
        assert "تمرين 2" in str(e) and "بضو أقوى" in str(e)
    assert E.list() == []
