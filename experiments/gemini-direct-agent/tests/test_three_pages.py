"""3-page answer sheet printed front/back: sheet 1 = pages 1-2, sheet 2 = page 3 + an empty back. Two students scanned duplex,
one after the other: page 3 stays with its own student and the empty backs are skipped without a complaint."""
import asyncio, json, tempfile
import numpy as np
import accounts, exams, exam_sheets as S
from tests.test_exam_omr import render, fill, scan
from tests.test_exam_lined import RAW


def test_third_page_stays_with_its_student():
    async def gen(system, prompt):
        return json.dumps(RAW), 1, 1
    async def vision(system, parts):
        return json.dumps({"answers": []}), 1, 1
    E = exams.Exams(accounts.Store("sqlite:///" + tempfile.mktemp(suffix=".db")), gen, vision, "m")
    ex = asyncio.run(E.make(9, "الرياضيات", [{"id": "", "ar": "x"}], ["x"], 60, "medium", 20, "en", sheet="lined", sheet_pages=3))
    lay, exam = ex["layout"], {**ex["exam"], "id": str(ex["id"])}
    pages = []
    for number in (12, 34):
        p = [render(S.page_svg(exam, lay, None, k)) for k in (1, 2, 3)]
        for c, d in ((2, number // 100), (1, number // 10 % 10), (0, number % 10)):
            fill(p[0], lay["id_grid"][c][d]["x"], lay["id_grid"][c][d]["y"] + 10)
        pages += p + [np.full_like(p[0], 255)]                     # the empty back of page 3
    bid = E.start_grading(ex["id"], b"", "x.pdf")
    asyncio.run(E.grade(bid, ex["id"], scan(pages), "class.pdf"))
    b = E.batch(bid)
    assert b["status"] == "done", b["progress"]
    res = {r["number"]: r for r in b["results"]}
    assert set(res) == {12, 34}
    assert res[12]["missing_pages"] == [] and res[34]["missing_pages"] == []
    assert "ملاحظات" not in b["progress"], b["progress"]
