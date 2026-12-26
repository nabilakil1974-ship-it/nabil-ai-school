import exams, exam_sheets as S, pymupdf


def test_sheets_pdf_pages():
    raw = {"title": "T", "questions": [{"type": "mcq", "stem": "x", "options": ["a", "b", "c", "d"], "key": "A", "marks": 1}] * 6 +
           [{"type": "written", "label": "Exercise 1", "stem": "s", "scheme": [{"point": "p", "marks": 14}]}]}
    e = {**exams.validate(raw, 20), "id": "5", "title": "T"}
    lay = S.layout(e, "lined", 2)
    pdf = pymupdf.open("pdf", S.sheets_pdf(e, lay, [], 3))
    assert pdf.page_count == 3 * len(lay["pages"])
    assert abs(pdf[0].rect.width - 595.3) < 1
