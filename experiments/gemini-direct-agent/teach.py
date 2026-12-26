"""Ustaz Nabil teaches a library lesson on his board.

The library lesson is the source of knowledge. Gemini turns it, once per lesson and board language, into Nabil's own
teaching script: sections of board steps (text, formula, figure) with what he says, and check questions after each
idea. The script is validated (structure, lengths, formulas, every figure drawn and checked by code) and stored in the
database, so every later student gets it with no AI cost. Re-explaining a step and judging a free answer are per-student
AI calls and count against the student's daily questions.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json

import jsonfix
import re
import unicodedata
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import Column, DateTime, Float, Integer, String, Table, Text, UniqueConstraint, insert, select

import accounts
import figures
import library

SCRIPT_VERSION = 4          # 3: a hidden «why» note per step; 4: a figure in the hook and in every section that can be drawn
teach_scripts = Table(
    "teach_scripts", accounts.metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("lesson_id", String(64), nullable=False),
    Column("board_lang", String(4), nullable=False),
    Column("version", Integer, nullable=False),
    Column("source_kind", String(12), nullable=False),
    Column("model", String(64), nullable=False),
    Column("input_tokens", Integer, nullable=False, default=0),
    Column("output_tokens", Integer, nullable=False, default=0),
    Column("estimated_usd", Float, nullable=False, default=0.0),
    Column("script", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("lesson_id", "board_lang", "version", name="uq_teach_script"),
)

TEACH_SYSTEM = """You are الأستاذ نبيل عقيل, a warm, rigorous Lebanese teacher, preparing ONE lesson you will teach live on your board.
You receive the lesson from the NABIL platform library. It is your source of knowledge: keep every fact, definition,
formula and value it gives; never invent content it does not support. Do NOT copy it: rebuild the explanation your own
way, like a teacher in class: hook -> idea -> definition -> rule/formula -> worked example -> the student's turn.
KEEP THE STUDENT AWAKE (the 90-second rule): no section lasts more than about 90 seconds without the student doing something.
- Section 1 is the HOOK: open with an official-exam-style question, a surprising fact or a quick challenge ("can you do this in
  30 seconds?"), then say what he will be able to do by the end (the goals).
- Every section: at most 3 short steps, then its own check question he must answer (choose, complete the step, or find the mistake).
- Use "spot the mistake" checks where students usually go wrong.
- The LAST section ends with an official-exam-style question on the whole lesson.
- "say" is spoken: 1-2 short, lively sentences, like talking to one student; never read the board aloud word for word.

Output ONLY JSON:
{"title": str,
 "goals": [str],                       # 2-4 short learning goals
 "sections": [                          # 3-8 sections, one idea each (the first is the hook)
   {"heading": str,
    "steps": [                          # 1-3 steps; each step = what appears on the board now + what Nabil says while writing it
      {"board": [ITEM, ...],            # 1-4 items
       "say": str,                      # 1-3 spoken sentences, Lebanese-friendly Arabic, technical terms in the board language
       "why": str}],                    # HIDDEN teacher's note, never shown or spoken: why this step, where each number comes from,
                                        # the rule used, the usual mistake here (1-3 sentences, Arabic) — used when the student asks «ليش؟»
    "check": {"question": str, "answers": [str], "explain": str} }],   # a short question on THIS idea; answers = accepted short answers
 "summary": [str]}                      # 3-6 lines for the final card

ITEM is one of:
 {"k":"t","text":str}                   # a line written on the board, in the BOARD LANGUAGE
 {"k":"f","latex":str}                  # one formula/equation in LaTeX (no $ signs)
 {"k":"fig","fig":FIG}                  # a figure, drawn and checked by code:
   FIG = {"kind":"molecule","smiles":str,"name":str}
       | {"kind":"reaction","reactants":[smiles],"products":[smiles],"coefficients":[int,...]}   # must balance
       | {"kind":"plot","expr":"python-like expression in x, e.g. x**2-4 or 1/(1+exp(-x))","xmin":num,"xmax":num,"xlabel":str,"ylabel":str,"title":str,"marks":[{"x":num,"label":str}]}
       | {"kind":"geometry","points":{"A":[x,y],...},"segments":[["A","B"]],"circles":[{"c":"O","r":num}],"right_angles":[["A","B","C"]],"labels":[{"x":num,"y":num,"text":str}]}
       | {"kind":"lesson_fig","ref":str}   # one of the lesson's own figure ids listed below
FIGURES MAKE THE LESSON: students learn from pictures. The HOOK section must show a figure, and every section whose idea
can be drawn must have at least one figure: the graph of the function being studied (with its key points marked), the
geometric figure with its points named exactly as in the text (so Nabil's pointer can show them), the molecule or the
reaction in chemistry. Name points in figures with capital letters (A, B, O, T1…) and use the same names in "board" and "say".
Never put a figure you are not sure is scientifically correct. Board text and formulas: correct and readable; one idea per line."""

MAX_SECTIONS, MAX_STEPS, MAX_ITEMS = 8, 6, 4
_locks: Dict[Tuple[str, str], asyncio.Lock] = {}


class ScriptError(ValueError):
    pass


def _clip(s: Any, n: int) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()[:n]


def _latex_ok(t: str) -> bool:
    depth = 0
    for ch in t:
        depth += (ch == "{") - (ch == "}")
        if depth < 0:
            return False
    return depth == 0 and "$" not in t and len(t) <= 300


def validate(raw: Dict[str, Any], figs: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
    """Clean, bounded script; every figure rendered and checked now (a wrong figure is dropped and noted, never shown)."""
    notes: List[str] = []
    if not isinstance(raw, dict) or not isinstance(raw.get("sections"), list):
        raise ScriptError("script without sections")
    out: Dict[str, Any] = {"title": _clip(raw.get("title"), 140), "goals": [_clip(g, 200) for g in (raw.get("goals") or [])[:4] if g],
                           "sections": [], "summary": [_clip(x, 240) for x in (raw.get("summary") or [])[:6] if x]}
    for si, sec in enumerate(raw["sections"][:MAX_SECTIONS]):
        steps = []
        for st in (sec.get("steps") or [])[:MAX_STEPS]:
            items = []
            for it in (st.get("board") or [])[:MAX_ITEMS]:
                k = it.get("k")
                if k == "t" and _clip(it.get("text"), 300):
                    items.append({"k": "t", "text": _clip(it.get("text"), 300)})
                elif k == "f" and it.get("latex"):
                    lx = str(it["latex"]).strip()
                    if _latex_ok(lx):
                        items.append({"k": "f", "latex": lx})
                    else:
                        notes.append(f"section {si + 1}: formula dropped (unbalanced): {lx[:60]}")
                elif k == "fig" and isinstance(it.get("fig"), dict):
                    spec = dict(it["fig"])
                    if spec.get("kind") == "lesson_fig":
                        ref = str(spec.get("ref") or "")
                        if ref not in figs:
                            notes.append(f"section {si + 1}: unknown lesson figure {ref[:20]}")
                            continue
                        fsvg = figs[ref]
                        spec = {"kind": "lesson_fig", "svg": fsvg[0] if isinstance(fsvg, list) else fsvg, "vb": fsvg[1] if isinstance(fsvg, list) and len(fsvg) > 1 else [660, 440]}
                    r = figures.render(spec)
                    if r.get("ok"):
                        items.append({"k": "fig", "kind": r["kind"], "svg": r["svg"], "vb": r["vb"], "caption": r.get("caption", ""), "checks": r.get("checks", [])})
                    else:
                        notes.append(f"section {si + 1}: figure dropped ({r.get('kind')}: {r.get('message') or r.get('error')})")
            say = _clip(st.get("say"), 600)
            if items or say:
                steps.append({"board": items, "say": say, "why": _clip(st.get("why"), 500)})
        if not steps:
            continue
        chk = sec.get("check") if isinstance(sec.get("check"), dict) else None
        check = None
        if chk and _clip(chk.get("question"), 300) and [a for a in (chk.get("answers") or []) if _clip(a, 120)]:
            check = {"question": _clip(chk["question"], 300), "answers": [_clip(a, 120) for a in chk["answers"][:6] if _clip(a, 120)],
                     "explain": _clip(chk.get("explain"), 500)}
        out["sections"].append({"heading": _clip(sec.get("heading"), 140), "steps": steps, "check": check})
    if len(out["sections"]) < 2:
        raise ScriptError("too few usable sections")
    if sum(1 for s in out["sections"] if s["check"]) < 1:
        raise ScriptError("no check question")
    return out, notes


def _json_of(text: str) -> Dict[str, Any]:
    return jsonfix.loads(text)


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", str(s or "")).lower().replace("−", "-").replace("،", ",").replace("٫", ".")
    s = s.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
    s = re.sub(r"[ًٌٍَُِّْـ]", "", s).replace("أ", "ا").replace("إ", "ا").replace("آ", "ا").replace("ة", "ه").replace("ى", "ي")
    s = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", s)          # a full stop goes, a decimal point stays (0.5)
    return re.sub(r"[\s\!\?؟:;\"'«»()]+", " ", s).strip()


def _number(s: str) -> Optional[float]:
    t = _norm(s).replace(" ", "").replace(",", ".")
    m = re.fullmatch(r"[a-z]?=?(-?\d+(?:\.\d+)?)(?:/(-?\d+(?:\.\d+)?))?[a-z%°]*", t)
    if not m:
        return None
    v = float(m.group(1))
    return v / float(m.group(2)) if m.group(2) and float(m.group(2)) else v


def local_match(answer: str, accepted: List[str]) -> bool:
    """Free check before asking the AI: same words, or the same number (1/3 = 0.333…, '18' = 'f(3) = 18')."""
    a = _norm(answer)
    if not a:
        return False
    na = _number(answer) or (_number(a.split("=")[-1]) if "=" in a else None)
    for acc in accepted:
        b = _norm(acc)
        if a == b or (len(b) >= 3 and b in a and len(a) <= len(b) + 25):
            return True
        nb = _number(acc) or (_number(b.split("=")[-1]) if "=" in b else None)
        if na is not None and nb is not None and abs(na - nb) <= 1e-3 * max(1.0, abs(nb)):
            return True
    return False


class Teacher:
    """Glue between the library, Gemini and the database. `generate(system, prompt) -> (text, in_tokens, out_tokens)` is injected."""

    def __init__(self, store: accounts.Store, generate, model: str):
        accounts.metadata.create_all(store.engine, tables=[teach_scripts])
        self.store, self.generate, self.model = store, generate, model

    def cached(self, lesson_id: str, board_lang: str) -> Optional[Dict[str, Any]]:
        with self.store.engine.connect() as c:
            row = c.execute(select(teach_scripts).where((teach_scripts.c.lesson_id == lesson_id) & (teach_scripts.c.board_lang == board_lang)
                                                        & (teach_scripts.c.version == SCRIPT_VERSION))).mappings().first()
        return json.loads(row["script"]) if row else None

    async def script(self, lesson_id: str, board_lang: str = "en") -> Dict[str, Any]:
        board_lang = board_lang if board_lang in ("en", "fr", "ar") else "en"
        hit = self.cached(lesson_id, board_lang)
        if hit:
            hit["cached"] = True
            return hit
        lock = _locks.setdefault((lesson_id, board_lang), asyncio.Lock())
        async with lock:                       # two students opening the same new lesson: one generation
            hit = self.cached(lesson_id, board_lang)
            if hit:
                hit["cached"] = True
                return hit
            src = await library.source(lesson_id)
            item = src["lesson"]
            if not item:
                raise ScriptError("lesson not in the library")
            self._budget_guard()
            figs_list = ", ".join(f'{k}' for k in list(src["figs"])[:12]) or "none"
            source_text = src["text"] or ("(The library has only the title of this lesson. Teach it from the official Lebanese curriculum for "
                                          f"grade {item['grade']} {item['subject']}{' ' + item['track'] if item['track'] else ''}; stay within that syllabus.)")
            prompt = (f"Lesson: {item['ar']} — {item['en']} (grade {item['grade']}, {item['subject']}{', track ' + item['track'] if item['track'] else ''}).\n"
                      f"BOARD LANGUAGE: {'English' if board_lang == 'en' else 'French' if board_lang == 'fr' else 'Arabic'}.\n"
                      f"The lesson's own figures you may reuse (lesson_fig ref): {figs_list}.\n\nLIBRARY LESSON:\n{source_text}")
            last: Exception = ScriptError("no attempt")
            total_in = total_out = 0
            for attempt in range(2):
                text, tin, tout = await self.generate(TEACH_SYSTEM, prompt if not attempt else prompt + "\n\nYour previous answer was not valid JSON of the required shape: " + str(last)[:200])
                total_in, total_out = total_in + tin, total_out + tout
                try:
                    script, notes = validate(_json_of(text), src["figs"])
                    break
                except (ValueError, KeyError, TypeError) as exc:
                    last = exc
            else:
                self._charge(total_in, total_out)
                raise ScriptError("the lesson script could not be built: " + str(last)[:200])
            est = self._charge(total_in, total_out)
            script.update({"lesson_id": lesson_id, "board_lang": board_lang, "source_kind": src["kind"], "notes": notes,
                           "from_library": src["kind"] in ("discover", "cache", "book", "file"), "grade": item["grade"], "subject": item["subject"],
                           "lesson_title": {"ar": item["ar"], "en": item["en"]}})
            with self.store.engine.begin() as c:
                c.execute(insert(teach_scripts).values(lesson_id=lesson_id, board_lang=board_lang, version=SCRIPT_VERSION, source_kind=src["kind"],
                                                       model=self.model, input_tokens=total_in, output_tokens=total_out, estimated_usd=est,
                                                       script=json.dumps(script, ensure_ascii=False), created_at=accounts.now()))
            script["cached"] = False
            return script

    # the lesson script is a platform cost, made once for every student: it counts in the monthly budget, not in a student's quota
    def _budget_guard(self) -> None:
        if accounts.BILLING_MODE == "paid":
            b = self.store.budget_status()
            if b["remaining_usd"] < accounts.cost_usd(self.model, 30000, 16000):
                raise accounts.QuotaError(503, "budget", "الأستاذ نبيل وصل لحدّ الاستعمال الشهري للمنصة.")

    def _charge(self, tin: int, tout: int) -> float:
        est = accounts.cost_usd(self.model, tin, tout)
        actual = est if accounts.BILLING_MODE == "paid" else 0.0
        month = accounts.this_month()
        self.store._ensure_month_row(month)
        with self.store.engine.begin() as c:
            c.execute(accounts.update(accounts.monthly_budget).where(accounts.monthly_budget.c.month == month).values(
                actual_usd=accounts.monthly_budget.c.actual_usd + actual, estimated_usd=accounts.monthly_budget.c.estimated_usd + est))
        return est

    async def reexplain(self, script: Dict[str, Any], section: int, step: int, note: str = "") -> Tuple[Dict[str, Any], int, int]:
        sec = script["sections"][section]
        st = sec["steps"][min(step, len(sec["steps"]) - 1)]
        board_txt = " | ".join(i.get("text") or i.get("latex") or ("[figure " + i.get("caption", "") + "]") for i in st["board"])
        prompt = (f"Lesson: {script.get('title')}. Section: {sec['heading']}.\nThe student did not understand this step:\nBOARD: {board_txt}\nSAID: {st['say']}\n"
                  f"{('Student says: ' + note[:300]) if note else ''}\nExplain THIS step again, simpler, with a different everyday example and smaller steps. "
                  'Output ONLY JSON: {"steps":[{"board":[ITEM...],"say":str}]} with 1-3 steps, items as before (k t or f only).')
        text, tin, tout = await self.generate(TEACH_SYSTEM, prompt)
        data = _json_of(text)
        fake = {"title": script.get("title"), "sections": [{"heading": sec["heading"], "steps": data.get("steps") or [], "check": {"question": "x", "answers": ["x"]}},
                                                          {"heading": "x", "steps": [{"board": [{"k": "t", "text": "x"}], "say": "x"}], "check": None}]}
        clean, _ = validate(fake, {})
        return {"steps": clean["sections"][0]["steps"]}, tin, tout

    async def judge(self, check: Dict[str, Any], answer: str) -> Tuple[Dict[str, Any], int, int]:
        prompt = (f"Question: {check['question']}\nAccepted answers: {check['answers']}\nTeacher's explanation: {check.get('explain', '')}\n"
                  f"Student's answer: {answer[:500]}\nIs the student's answer correct (same meaning or an equivalent value)? "
                  'Output ONLY JSON: {"correct": true|false, "feedback": "one or two encouraging sentences in Lebanese-friendly Arabic, saying what is right or what to fix"}')
        text, tin, tout = await self.generate(TEACH_SYSTEM, prompt)
        data = _json_of(text)
        return {"correct": bool(data.get("correct")), "feedback": _clip(data.get("feedback"), 400)}, tin, tout
