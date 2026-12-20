"""The economical grader: two cheaper readings, the strong model only on what they leave open. Fake markers, no network."""
import asyncio, json, tempfile
import numpy as np
import pytest

import accounts, ai_meter, exams, main

Q = [{"id": "q1", "type": "open", "label": "Exercise 1", "marks": 2.0, "stem": "s", "answer": "a", "scheme": [{"point": "x", "marks": 1.0}, {"point": "y", "marks": 1.0}]},
     {"id": "q2", "type": "open", "label": "Exercise 2", "marks": 1.0, "stem": "s", "answer": "a", "scheme": [{"point": "z", "marks": 1.0}]}]


def ans(**k):
    """q1="ok,wrong" → the answer JSON of one marker."""
    out = []
    for qid, v in k.items():
        if v == "absent":
            out.append({"id": qid, "found": False, "points": []})
        else:
            out.append({"id": qid, "found": True, "points": [{"i": i, "verdict": x, "earned": 0, "img": 1, "line": i + 1, "note": ""} for i, x in enumerate(v.split(","))]})
    return json.dumps({"answers": out})


def run(eco0, eco1, strong, mode="economy"):
    asked = []

    async def economy(system, parts, which):
        r = (eco0, eco1)[which]
        if r is None:
            raise RuntimeError("down")
        return r, 10, 10

    async def grader(system, parts):
        asked.append([q["id"] for q in Q if any(isinstance(p, str) and f"=== {q['id']} " in p for p in parts)])
        if strong is None:
            raise RuntimeError("down")
        return strong, 10, 10
    E = exams.Exams(accounts.Store("sqlite:///" + tempfile.mktemp(suffix=".db")), None, None, "m", grader=grader, economy=economy)
    boxes = {"__free1": {"empty": False, "crop": np.full((1600, 1100), 255, np.uint8)}}

    async def go():
        exams.GRADE_MODE.set(mode)
        m = ai_meter.Meter(); ai_meter.METER.set(m)
        return await E._mark_free({"questions": Q}, boxes), m
    out, meter = asyncio.run(go())
    return out, asked, meter


def test_agreement_never_calls_the_strong_model():
    out, asked, m = run(ans(q1="ok,wrong", q2="ok"), ans(q1="ok,wrong", q2="ok"), None)
    assert asked == [] and out["q1"]["mark"] == 1.0 and out["q2"]["mark"] == 1.0 and not out["q1"]["review"]
    assert (m.exercises, m.escalated) == (2, 0)


def test_only_the_open_exercise_goes_up_and_the_strong_reading_settles_it():
    out, asked, m = run(ans(q1="ok,ok", q2="ok"), ans(q1="ok,wrong", q2="ok"), ans(q1="ok,wrong"))
    assert asked == [["q1"]] and out["q1"]["mark"] == 1.0 and not out["q1"]["review"] and m.escalated == 1


def test_strong_alone_against_both_goes_to_the_teacher():
    out, _, _ = run(ans(q1="unclear,ok", q2="ok"), ans(q1="ok,ok", q2="ok"), ans(q1="wrong,ok"))
    assert out["q1"]["review"] and out["q1"]["mark"] == 1.0                    # the settled step counts, the open one waits for him


def test_a_step_missing_from_the_strong_reading_is_never_filled_from_the_others():
    out, _, _ = run(ans(q1="ok,ok", q2="ok"), ans(q1="ok,wrong", q2="ok"), ans(q1="ok"))
    assert out["q1"]["mark"] == 1.0


def test_unclear_and_not_found_are_never_settled_by_the_economical_markers():
    _, asked, _ = run(ans(q1="absent", q2="unclear"), ans(q1="absent", q2="unclear"), ans(q1="ok,ok", q2="ok"))
    assert asked == [["q1", "q2"]]
    out, _, _ = run(ans(q1="absent", q2="ok"), ans(q1="absent", q2="ok"), ans(q1="ok,ok"))
    assert out["q1"]["review"] and out["q1"]["mark"] == 0.0                    # both missed it, the strong one found it: the teacher looks


def test_one_marker_down_everything_goes_up_both_down_old_way():
    out, asked, _ = run(ans(q1="ok,ok", q2="ok"), None, ans(q1="ok,ok", q2="ok"))
    assert asked == [["q1", "q2"]] and out["q1"]["mark"] == 2.0
    out, asked, _ = run(None, None, ans(q1="ok,ok", q2="ok"))
    assert len(asked) == 2 and out["q1"]["mark"] == 2.0                        # the strong model twice, as before
    out, _, _ = run(ans(q1="ok,ok", q2="ok"), ans(q1="ok,wrong", q2="ok"), None)
    assert out["q1"]["review"]                                                 # no strong reading: never guessed


def test_strong_mode_is_the_old_behaviour():
    out, asked, _ = run(None, None, ans(q1="ok,wrong", q2="ok"), mode="strong")
    assert len(asked) == 2 and out["q1"]["mark"] == 1.0


def test_boxes_sheet():
    calls = []

    async def economy(system, parts, which):
        return json.dumps({"answers": [{"id": "q1", "readable": True, "mark": [2, 1][which]}, {"id": "q2", "readable": True, "mark": 1}]}), 1, 1

    async def grader(system, parts):
        calls.append(1)
        return json.dumps({"answers": [{"id": "q1", "readable": True, "mark": 1}]}), 1, 1
    E = exams.Exams(accounts.Store("sqlite:///" + tempfile.mktemp(suffix=".db")), None, None, "m", grader=grader, economy=economy)
    b = {"empty": False, "crop": np.full((200, 800), 255, np.uint8)}
    out = asyncio.run(E._mark_written({"questions": Q}, {"q1": b, "q2": b}))
    assert calls == [1] and out["q1"]["mark"] == 1.0 and out["q2"]["mark"] == 1.0


def test_cost_is_taken_from_openrouter_and_runs_on_the_code_key(monkeypatch):
    import httpx
    seen = []

    class C:
        def __init__(self, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

        async def post(self, url, headers=None, json=None):
            seen.append((headers["Authorization"], json["model"]))
            return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}], "usage": {"prompt_tokens": 5, "completion_tokens": 5, "cost": 0.0123}})
    monkeypatch.setattr(httpx, "AsyncClient", C)

    async def go():
        m = ai_meter.Meter(); ai_meter.METER.set(m); main._EXAM_CODE_KEY.set("sk-student")
        await main._grade_economy("s", ["x"], 0); await main._grade_economy("s", ["x"], 1); await main._grade_vision("s", ["x"])
        return m
    m = asyncio.run(go())
    assert [a for a, _ in seen] == ["Bearer sk-student"] * 3 and len({b for _, b in seen}) == 3
    assert m.key_usd == pytest.approx(0.0369) and m.free_usd == 0


def test_a_class_of_thirty_never_costs_more_than_its_budget():
    """Everything disagrees on every copy (the worst case): the third marker is asked only while the class's budget allows it."""
    light, third, up = 0.033, 0.04, []

    async def economy(system, parts, which):
        ai_meter.record("m", on_key=True, usd=[light, 0.0105][which])
        return (ans(q1="ok,ok", q2="ok"), ans(q1="ok,wrong", q2="wrong"))[which], 1, 1

    async def grader(system, parts):
        up.append(1); ai_meter.record("s", on_key=True, usd=third)
        return ans(q1="ok,ok", q2="ok"), 1, 1
    E = exams.Exams(accounts.Store("sqlite:///" + tempfile.mktemp(suffix=".db")), None, None, "m", grader=grader, economy=economy)
    boxes = {"__free1": {"empty": False, "crop": np.full((1600, 1100), 255, np.uint8)}}

    async def go():
        m = ai_meter.Meter(); ai_meter.METER.set(m)
        review = 0
        for n in range(30):
            m.copies, m.done, m.budget = 30, n, exams.COPY_BUDGET * 30
            review += (await E._mark_free({"questions": Q}, boxes))["q2"]["review"]
        return m, review
    m, review = asyncio.run(go())
    assert m.total_usd <= 1.5 and 0 < len(up) < 30 and review == 30 - len(up) and m.left_to_teacher == 2 * review
