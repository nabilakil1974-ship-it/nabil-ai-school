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


def test_a_class_of_thirty_with_six_pages_each_inside_its_budget_and_together():
    """Everything disagrees on every copy (the worst case). Each student wrote 6 pages: still one copy, a few copies at the same time."""
    up, now, most = [], [0], [0]

    async def economy(system, parts, which):
        now[0] += 1; most[0] = max(most[0], now[0]); await asyncio.sleep(0.002); now[0] -= 1
        assert sum(isinstance(p, tuple) for p in parts) == 6                  # the six pages are read together, in one request
        ai_meter.record("m", on_key=True, usd=[0.012, 0.004][which])
        return (ans(q1="ok,ok", q2="ok"), ans(q1="ok,wrong", q2="wrong"))[which], 1, 1

    async def grader(system, parts):
        up.append(1); ai_meter.record("s", on_key=True, usd=0.02)
        return ans(q1="ok,ok", q2="ok"), 1, 1
    E = exams.Exams(accounts.Store("sqlite:///" + tempfile.mktemp(suffix=".db")), None, None, "m", grader=grader, economy=economy)
    E._progress = lambda *a, **k: None
    boxes = {f"__free{i}": {"empty": False, "crop": np.full((160, 110), 255, np.uint8)} for i in range(1, 7)}
    sheets = {f"s{n}": {"pages": {i: None for i in range(1, 7)}, "read": {"boxes": boxes}} for n in range(30)}

    async def go():
        m = ai_meter.Meter(); ai_meter.METER.set(m)
        return m, await E._mark_class(1, {"questions": Q}, sheets)
    m, out = asyncio.run(go())
    assert len(out) == 30 and m.total_usd <= 1.2 and m.total_usd == pytest.approx(30 * 0.016 + len(up) * 0.02)
    assert len(up) == 30 and m.left_to_teacher == 0 and m.escalated == 60                     # cheap enough for the third marker everywhere
    assert 2 < most[0] <= 2 * exams.TOGETHER
    assert exams.weight(2) == exams.weight(6) == 1 and exams.weight(8) == pytest.approx(1.2)


def test_the_budget_still_stops_the_third_marker():
    up = []

    async def economy(system, parts, which):
        ai_meter.record("m", on_key=True, usd=0.015)
        return (ans(q1="ok,ok", q2="ok"), ans(q1="ok,wrong", q2="ok"))[which], 1, 1

    async def grader(system, parts):
        up.append(1); ai_meter.record("s", on_key=True, usd=0.02)
        return ans(q1="ok,ok"), 1, 1
    E = exams.Exams(accounts.Store("sqlite:///" + tempfile.mktemp(suffix=".db")), None, None, "m", grader=grader, economy=economy)
    E._progress = lambda *a, **k: None
    b = {"__free1": {"empty": False, "crop": np.full((160, 110), 255, np.uint8)}}

    async def go():
        m = ai_meter.Meter(); ai_meter.METER.set(m)
        return m, await E._mark_class(1, {"questions": Q}, {str(n): {"pages": {1: None}, "read": {"boxes": b}} for n in range(30)})
    m, out = asyncio.run(go())
    assert 0 < len(up) < 30 and m.total_usd <= 1.2 and sum(x["q1"]["review"] for x in out.values()) == 30 - len(up)


def test_half_price_tier_first_then_the_normal_one_then_the_older_model(monkeypatch):
    import httpx
    seen, plan = [], []

    class C:
        def __init__(self, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

        async def post(self, url, headers=None, json=None):
            seen.append((json["model"].split("/")[1], json.get("service_tier")))
            return httpx.Response(plan.pop(0) if plan else 200, json={"choices": [{"message": {"content": "{}"}}], "usage": {"cost": 0.001}})
    monkeypatch.setattr(httpx, "AsyncClient", C)

    async def go():
        ai_meter.METER.set(ai_meter.Meter()); main._EXAM_CODE_KEY.set("sk-student")
        await main._grade_economy("s", ["x"], 0)
    asyncio.run(go()); assert seen == [("gemini-3.6-flash", "flex")]
    seen.clear(); plan[:] = [429]; asyncio.run(go()); assert seen == [("gemini-3.6-flash", "flex"), ("gemini-3.6-flash", None)]
    seen.clear(); plan[:] = [404, 404]; asyncio.run(go()); assert seen[-1] == ("gemini-3.5-flash", "flex")
