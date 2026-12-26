import exams


def _ex(n_parts):
    return {"questions": [{"type": "mcq"}] + [{"type": "written", "parts": [{}] * p} for p in n_parts]}


def test_auto_pages():
    assert exams.auto_pages(_ex([2, 2])) == 2
    assert exams.auto_pages(_ex([3, 3, 3])) == 3
    assert exams.auto_pages(_ex([4, 4, 4])) == 4
