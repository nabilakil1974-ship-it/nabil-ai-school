import exams


def _raw(marks):
    qs = [{"type": "mcq", "stem": "x", "options": ["a", "b", "c", "d"], "key": "A", "marks": 1} for _ in range(5)]
    for i, m in enumerate(marks):
        qs.append({"type": "written", "stem": f"ex{i}", "scheme": [{"point": "p1", "marks": m / 2}, {"point": "p2", "marks": m / 2}]})
    return {"questions": qs}


def test_17_becomes_20():
    ex = exams.validate(_raw([4, 4, 4]), 20)
    assert sum(q["marks"] for q in ex["questions"]) == 20
    for q in ex["questions"]:
        if q["type"] == "written":
            assert abs(sum(p["marks"] for p in q["scheme"]) - q["marks"]) < 1e-9
            assert all(p["marks"] * 4 == int(p["marks"] * 4) for p in q["scheme"])


def test_22_becomes_20():
    assert sum(q["marks"] for q in exams.validate(_raw([6, 6, 5]), 20)["questions"]) == 20


def test_far_off_still_refused():
    try:
        exams.validate(_raw([1]), 20)
        assert False
    except exams.ExamError:
        pass
