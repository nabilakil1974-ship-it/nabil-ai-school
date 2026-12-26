import asyncio, json, tempfile
import accounts, exams
from tests.test_exam_lined import RAW


def test_delete_exam():
    store = accounts.Store("sqlite:///" + tempfile.mktemp(suffix=".db"))
    async def gen(system, prompt):
        return json.dumps(RAW), 10, 10
    async def vision(system, parts):
        return "{}", 0, 0
    E = exams.Exams(store, gen, vision, "m")
    a = asyncio.run(E.make(9, "الرياضيات", [{"id": "", "ar": "x"}], ["x"], 60, "medium", 20, "en"))
    b = asyncio.run(E.make(9, "الرياضيات", [{"id": "", "ar": "y"}], ["y"], 60, "medium", 20, "ar"))
    E.start_grading(a["id"], b"", "s.pdf")
    E.delete(a["id"])
    assert [e["id"] for e in E.list()] == [b["id"]]
    try:
        E.get(a["id"]); assert False
    except exams.ExamError:
        pass
