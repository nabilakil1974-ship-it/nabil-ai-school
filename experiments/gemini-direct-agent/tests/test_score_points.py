import exams

Q = {"id": "w2", "marks": 3.75, "scheme": [{"point": "denominator 6a", "marks": 0.75}, {"point": "19/6a", "marks": 1},
                                          {"point": "12/18=2/3", "marks": 1}, {"point": "2a/3b", "marks": 1}]}


def test_mark_is_sum_of_points_not_model_total():
    a = {"found": True, "mark": 3.75, "points": [{"i": 0, "verdict": "ok", "img": 1, "y": .2}, {"i": 1, "verdict": "ok", "img": 1, "y": .25},
                                                  {"i": 2, "verdict": "ok", "img": 1, "y": .3}, {"i": 3, "verdict": "wrong", "img": 1, "y": .3, "note": "should be 2a/3b"}]}
    r = exams._score_points(Q, a, ["__free1"])
    assert r["mark"] == 2.75 and not r["review"] and len(r["at"]) == 4 and r["at"][3]["note"] == "should be 2a/3b"


def test_unclear_goes_to_teacher_and_missing_is_zero():
    a = {"found": True, "points": [{"i": 0, "verdict": "unclear", "img": 1, "y": .2}, {"i": 1, "verdict": "ok", "img": 1, "y": .3}]}
    r = exams._score_points(Q, a, ["__free1"])
    assert r["review"] and r["mark"] == 1
