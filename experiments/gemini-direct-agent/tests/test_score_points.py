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


def test_two_markings_disagree_goes_to_teacher():
    a = {"found": True, "points": [{"i": 0, "verdict": "ok", "img": 1, "line": 3}, {"i": 1, "verdict": "ok", "img": 1, "line": 4},
                                    {"i": 2, "verdict": "ok", "img": 1, "line": 5}, {"i": 3, "verdict": "ok", "img": 1, "line": 5}]}
    b = {"found": True, "points": [{"i": 0, "verdict": "ok", "img": 1, "line": 3}, {"i": 1, "verdict": "ok", "img": 1, "line": 4},
                                    {"i": 2, "verdict": "ok", "img": 1, "line": 5}, {"i": 3, "verdict": "wrong", "img": 1, "line": 5, "note": "2a/3"}]}
    r = exams._score_points(Q, exams._agree(Q, a, b), ["__free1"], {"__free1": 1100})
    assert r["review"] and r["mark"] == 2.75
    assert abs(r["at"][0]["y"] - (62 * 3 - 25) / 1100) < 1e-9          # line 3 of the image → where it sits on the page
    assert "check: 1 or 0" in r["at"][3]["note"]


def test_two_markings_agree_keep_mark():
    a = {"found": True, "points": [{"i": k, "verdict": "ok", "img": 1, "line": k + 1} for k in range(4)]}
    r = exams._score_points(Q, exams._agree(Q, a, a), ["__free1"], {"__free1": 1100})
    assert r["mark"] == 3.75 and not r["review"]
