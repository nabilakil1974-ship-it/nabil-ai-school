"""Ustaz Nabil's exams for teachers: make an exam (official-exam style, CRDP lessons, marking scheme), print the paper,
the marking scheme and one answer sheet per student, then grade the scanned sheets with a red pen.

Each exam has a number (1, 2, 3, ...) that the teacher finds again in «مسابقاتي». Marks are in quarters (0.25).
Multiple-choice bubbles and the student's number are read by code (free, exact). Handwritten answers are read and
marked by Gemini against the marking scheme; when the writing cannot be read with confidence the answer is flagged
«بحاجة لمراجعة الأستاذ» instead of guessed, and the teacher can change any mark.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import io
import contextvars
import logging
import json

import jsonfix
import os
import re
import threading
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import Column, DateTime, Float, Integer, LargeBinary, String, Table, Text, insert, select, update

import accounts
import ai_meter
import exam_omr as O
import exam_sheets as S

logger = logging.getLogger("nabil.exams")
# "economy" | "strong" for one grading only (the before/after comparison); empty = the service's NABIL_GRADE_MODE.
COPY_BUDGET = float(os.getenv("NABIL_GRADE_COPY_USD", "0.04"))          # real cost allowed per student copy of up to 6 pages (he pays 2 ×, never above 0.08 $)
TOGETHER = 6                                                           # copies marked at the same time
THIRD_USD = 0.02                                                     # the usual cost of one reading by the third marker
GRADE_MODE: "contextvars.ContextVar[str]" = contextvars.ContextVar("nabil_grade_mode", default="")

exams_t = Table(
    "exams", accounts.metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),      # the exam number the teacher sees
    Column("title", String(200), nullable=False),
    Column("meta", Text, nullable=False),
    Column("exam", Text, nullable=False),
    Column("layout", Text, nullable=False),
    Column("students", Text, nullable=False, default="[]"),
    Column("created_at", DateTime(timezone=True), nullable=False),
)
exam_batches = Table(
    "exam_batches", accounts.metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("exam_id", Integer, nullable=False),
    Column("status", String(16), nullable=False),
    Column("progress", String(200), nullable=False, default=""),
    Column("results", Text, nullable=False, default="[]"),
    Column("graded_pdf", LargeBinary, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
)

DIFFICULTY = {"easy": "سهلة", "medium": "متوسطة", "hard": "صعبة"}


class ExamError(ValueError):
    pass


def q4(x: Any) -> float:
    return round(float(x) * 4) / 4


# ---------------- making the exam ----------------
EXAM_SYSTEM = """You are الأستاذ نبيل عقيل, an experienced Lebanese teacher writing a school exam (مسابقة) in the style of the
Lebanese official exams (CRDP). Output ONLY JSON:
{"title": str, "instructions": [str],
 "questions": [
   {"id": "q1", "label": "1", "type": "mcq", "stem": str, "options": [str, str, str, str], "key": "A"|"B"|"C"|"D", "marks": number,
    "figure": FIG|null},
   ...,
   {"id": "w1", "label": "Exercise 1" or "تمرين 1", "type": "written", "stem": str,
    "figure": FIG|null,                                   # the figure the exercise is about (drawn and checked by code)
    "parts": [{"label": "a", "text": str}],               # sub-questions
    "answer": str,                                        # the full model answer, step by step
    "scheme": [{"point": str, "marks": number}]}           # أسس التصحيح: what earns each mark, marks in quarters, sum = the exercise marks
 ]}
FIG = {"kind":"geometry","points":{"A":[x,y],...},"segments":[["A","B"]],"circles":[{"c":"O","r":num}],
        "right_angles":[["A","B","C"]],"parallel":[[["A","B"],["C","D"]]],"angles":[{"at":"B","from":"A","to":"C","label":"65°" or "x"}],
        "labels":[{"x":num,"y":num,"text":str}]}   # parallel lines + transversal, triangles, circles; coordinates must make every
                                                   # given angle measure and every parallel pair true (they are checked)
    | {"kind":"plot","expr":"python-like expression in x","xmin":num,"xmax":num,"xlabel":str,"ylabel":str,"title":str,"marks":[{"x":num,"label":str}]}
    | {"kind":"molecule","smiles":str,"name":str}
    | {"kind":"reaction","reactants":[smiles],"products":[smiles],"coefficients":[int,...]}
RULES:
- CONTENT: ONLY what the given lessons teach, at THIS grade's level of the Lebanese curriculum: no notion, notation or method
  the lesson does not contain (e.g. no absolute-value notation |x| if the lesson does not teach it).
- LEVEL: like the official exams, not a quiz. Multiple choice tests understanding and the usual mistakes (distractors are
  the results of typical errors), never a one-step recall. The written exercises are problems in several linked steps
  (given data, then a, b, c… each using the previous result), with at least one question that asks to justify or prove.
  "medium" = a good official-exam paper; "hard" = the hardest official-exam questions; "easy" = still several steps.
- FIGURES: whenever the subject has them, the exam has them — geometry (parallel lines cut by a transversal with the angles to
  find, triangles, circles…), graphs of functions, physics set-ups that can be drawn as geometry, molecules and reactions in
  chemistry. Name the points with capital letters and use exactly the same names in the text. Ask questions ABOUT the figure.
- Options are written WITHOUT their letter (no "A)" inside the option text).
- LANGUAGE: the whole exam is in the requested language (labels "Exercise 1", the scheme points, the model answers too).
- Every mark is a multiple of 0.25; the total of all marks is exactly the requested total. Formulas in LaTeX inside \\( \\).
- Fit the duration: a good student must finish in time.
- MODEL PAPER: when one is given, it is a paper written on the pattern of the Lebanese official sessions. Follow its LAYOUT and
  its way of MARKING: a short context, then linked numbered parts (1, 2a, 2b…) that build on each other, a "show that…"/"deduce"
  part that lets a student who missed the previous step go on, marks per part in quarters that match the work, and a scheme
  that lists each step of the solution with its mark. NEVER copy its content or its level: the content is ONLY the given
  lessons, at the given grade (a grade-7 exam stays grade 7 even if the model is a grade-9 paper).
- SCHEME: one line per gradable step (method, then result; justification separately), never one line for a whole exercise;
  the model answer is complete and neat, as a teacher would give it to the class after the exam."""


def _figure(spec: Any, strict: bool = False) -> Optional[Dict[str, Any]]:
    """A figure of the exam, drawn and checked by code (the same engine as the lessons). A wrong one is never printed: while
    there are attempts left it is sent back to be fixed (strict), at the last attempt it is dropped."""
    if not isinstance(spec, dict) or not spec.get("kind"):
        return None
    try:
        import figures
        r = figures.render(spec)
    except Exception as exc:
        r = {"ok": False, "message": str(exc)}
    if r.get("ok"):
        return {"svg": r["svg"], "kind": r.get("kind"), "caption": r.get("caption", "")}
    if strict:
        raise ExamError("figure is wrong: " + str(r.get("message") or r.get("error") or "")[:160])
    return None


def _rescale(out: List[Dict[str, Any]], total: float) -> None:
    """Scale every question (and each line of its marking scheme) so the paper adds up to exactly `total`, in quarter marks."""
    got = sum(q["marks"] for q in out)
    f = total / got
    for q in out:
        q["marks"] = max(0.25, q4(q["marks"] * f))
    diff = q4(total - sum(q["marks"] for q in out))
    big = max(out, key=lambda q: q["marks"])
    big["marks"] = q4(big["marks"] + diff)
    for q in out:
        sc = q.get("scheme")
        if not sc:
            continue
        g = sum(p["marks"] for p in sc)
        for p in sc:
            p["marks"] = max(0.25, q4(p["marks"] * q["marks"] / g))
        d = q4(q["marks"] - sum(p["marks"] for p in sc))
        top = max(sc, key=lambda p: p["marks"])
        top["marks"] = q4(top["marks"] + d)


def validate(raw: Dict[str, Any], total: float, strict: bool = False) -> Dict[str, Any]:
    qs = raw.get("questions") if isinstance(raw, dict) else None
    if not isinstance(qs, list) or not qs:
        raise ExamError("no questions")
    out, seen, nm, nw = [], set(), 0, 0
    for q in qs:
        t = "mcq" if q.get("type") == "mcq" else "written"
        marks = q4(q.get("marks") or sum(float(p.get("marks") or 0) for p in q.get("scheme") or []))
        if marks <= 0:
            raise ExamError("a question without marks")
        if t == "mcq":
            nm += 1
            opts = [re.sub(r"^\s*\(?[A-Da-d][).:\-]\s*", "", str(o)).strip() for o in (q.get("options") or [])][:4]
            key = str(q.get("key") or "").strip().upper()[:1]
            if len(opts) != 4 or key not in "ABCD" or not key:
                raise ExamError("bad multiple-choice question")
            item = {"id": f"q{nm}", "label": str(nm), "type": "mcq", "stem": re.sub(r"^\s*\(?\d+\s*[).:\-]\s*", "", str(q.get("stem") or "")).strip(),
                    "options": opts, "key": key, "marks": marks, "fig": _figure(q.get("figure"), strict)}
        else:
            nw += 1
            scheme = [{"point": str(p.get("point") or "").strip(), "marks": q4(p.get("marks") or 0)} for p in (q.get("scheme") or []) if p]
            scheme = [p for p in scheme if p["point"] and p["marks"] > 0]
            if not scheme:
                raise ExamError("an exercise without a marking scheme")
            if abs(sum(p["marks"] for p in scheme) - marks) > 1e-6:      # the scheme must add up to the exercise
                marks = q4(sum(p["marks"] for p in scheme))
            item = {"id": f"w{nw}", "label": str(q.get("label") or f"تمرين {nw}"), "type": "written", "stem": str(q.get("stem") or "").strip(),
                    "parts": [{"label": str(p.get("label") or "").strip().rstrip(").-:"), "text": str(p.get("text") or "")} for p in (q.get("parts") or []) if isinstance(p, dict)],
                    "answer": str(q.get("answer") or ""), "scheme": scheme, "marks": marks, "fig": _figure(q.get("figure"), strict)}
        out.append(item)
    out.sort(key=lambda q: q["type"] != "mcq")                          # multiple choice first, like the official exams
    got = sum(q["marks"] for q in out)
    if abs(got - total) > 1e-6:
        if not (total * 0.5 <= got <= total * 1.5):
            raise ExamError(f"marks add up to {got}, not {total}")
        _rescale(out, total)                                            # the model often miscounts by a few marks: share them out evenly
    if len(out) > 40 or nm > 24:
        raise ExamError("too many questions")
    return {"title": str(raw.get("title") or "").strip()[:160], "instructions": [str(x)[:300] for x in (raw.get("instructions") or [])][:6], "questions": out}


def _json(text: str) -> Dict[str, Any]:
    return jsonfix.loads(text)


READ_LIKE_A_TEACHER = (
    "HOW TO READ: these are children's handwritten answers, often messy, crossed out, squeezed or crooked. Read them the way an "
    "experienced teacher does: first solve the exercise yourself so you know what is right; then read the whole answer line by line, "
    "using the question, the student's previous lines and the maths they are doing to work out unclear characters (1/7, 4/9, 5/S, "
    "a/9, x/×, 2/z, minus signs, exponents, decimal points). Crossed-out work is ignored. Accept a reading only if the ink supports "
    "it; if two readings are possible and they would get different marks, that step is \"unclear\" (the teacher decides). A faint or "
    "missing small mark (a minus sign, a decimal point, an exponent) is NOT a mistake when the student's own NEXT line clearly uses "
    "it (e.g. x²−9 written faintly, then the next line correctly subtracts 9): count it as written. If nothing settles it, "
    "\"unclear\" — never \"wrong\" for what may only be bad writing. But a RESULT is read as written: a letter, factor or term "
    "missing from an answer (2a/3 instead of 2a/3b), a wrong number or a wrong sign that the next lines also carry, is a mistake. A different "
    "but correct method earns the marks of the steps it covers; a right final number with no or wrong working does not earn the "
    "working's marks. ")


IMPORT_SYSTEM = """You read a school exam paper (مسابقة) written by a teacher, and its marking scheme (أسس التصحيح), and copy them
into JSON so the exam can be graded. Output ONLY JSON:
{"title": str, "total": number, "instructions": [str], "scheme_written_by_nabil": bool,
 "questions": [
   {"type": "mcq", "label": "1", "stem": str, "options": [str, str, str, str], "key": "A"|"B"|"C"|"D", "marks": number},
   {"type": "written", "label": "Exercise 1" or "تمرين 1" (as on the paper), "stem": str, "parts": [{"label": "a", "text": str}],
    "answer": str, "scheme": [{"point": str, "marks": number}], "marks": number}
 ]}
RULES:
- COPY the paper exactly as the teacher wrote it: the same questions, in the same order, the same numbers, the same marks.
  Never add, drop, change or "improve" a question. Formulas in LaTeX inside \\( \\).
- A question with exactly 4 choices to tick is "mcq" (options without their letter; key = the right one from the scheme).
  Choice questions with another number of choices, true/false, fill-in and every other question are "written".
- "total": the total written on the paper (usually 20); otherwise the sum of the marks.
- SCHEME: take it from the teacher's marking scheme, line by line, with its marks (quarters). Each written question's
  scheme adds up to that question's marks. If no scheme was given, or a question is missing from it, write the steps
  yourself in the exam's language (and set scheme_written_by_nabil true); "answer" is the full model answer.
- READ CHECK FIRST: if any word, number, formula, mark or figure you need cannot be read for sure (blurred, dark, cut off,
  glare, tilted, too small), do NOT guess: output {"unclear": ["<what, in Arabic: e.g. تمرين 2 الفرع ب مش واضح>"],
  "advice": "<one short Arabic sentence: e.g. صوّر الصفحة 2 من فوق بضو أقوى وبلا لمعة>", "questions": []}.
- A paper that is not an exam: {"unclear": ["هيدا الملف مش مسابقة"], "advice": "", "questions": []}."""


def _doc_parts(mime: str, data: bytes, name: str) -> List[Any]:
    """A file the teacher uploaded, as parts for the model: Word as its text (tables too), PDF and photos as they are."""
    n = (name or "").lower()
    if n.endswith(".docx") or "wordprocessingml" in (mime or ""):
        from docx import Document
        d = Document(io.BytesIO(data))
        lines = [p.text for p in d.paragraphs]
        for t in d.tables:
            for row in t.rows:
                lines.append(" | ".join(c.text for c in row.cells))
        return ["\n".join(x for x in lines if x.strip())[:60000]]
    if n.endswith(".pdf") or mime == "application/pdf":
        return [("application/pdf", data, name or "exam.pdf")]
    if (mime or "").startswith("image/"):
        return [(mime, data, name or "exam-image")]
    raise ExamError("نوع الملف مش مدعوم: ابعت PDF أو Word (docx) أو صورة.")


def auto_pages(exam: Dict[str, Any]) -> int:
    """How many A4 pages of ruled lines the answers need (2, 3 or 4), from how much there is to write."""
    units = sum(max(1, len(q.get("parts") or [])) for q in exam["questions"] if q["type"] != "mcq")
    return 2 if units <= 6 else 3 if units <= 10 else 4


class Exams:
    def __init__(self, store: accounts.Store, generate, vision, model: str, grader=None, economy=None):
        """generate(system, prompt) -> (text, tin, tout); vision(system, parts) -> (text, tin, tout), parts = [str | (mime, bytes)]."""
        accounts.metadata.create_all(store.engine, tables=[exams_t, exam_batches])
        self.store, self.generate, self.vision, self.model = store, generate, vision, model
        self.grader = grader or vision                       # marking handwriting: the strongest model we have
        self.economy = economy                               # economy(system, parts, which 0|1): two cheaper independent markers

    def _charge(self, tin: int, tout: int) -> None:
        est = accounts.cost_usd(self.model, tin, tout)
        actual = est if accounts.BILLING_MODE == "paid" else 0.0
        month = accounts.this_month()
        self.store._ensure_month_row(month)
        with self.store.engine.begin() as c:
            c.execute(update(accounts.monthly_budget).where(accounts.monthly_budget.c.month == month).values(
                actual_usd=accounts.monthly_budget.c.actual_usd + actual, estimated_usd=accounts.monthly_budget.c.estimated_usd + est))

    def _guard(self) -> None:
        if accounts.BILLING_MODE == "paid" and self.store.budget_status()["remaining_usd"] < accounts.cost_usd(self.model, 40000, 20000):
            raise accounts.QuotaError(503, "budget", "وصلنا لحدّ الاستعمال الشهري للمنصة.")

    async def make(self, grade: int, subject: str, lessons: List[Dict[str, Any]], sources: List[str], duration: int,
                   difficulty: str, total: float = 20, language: str = "ar", klass: str = "", owner: str = "",
                   sheet: str = "lined", sheet_pages: int = 2) -> Dict[str, Any]:
        self._guard()
        lang = {"ar": "Arabic", "en": "English", "fr": "French"}.get(language, "Arabic")
        prompt = (f"Grade {grade}, subject {subject}. Duration {duration} minutes. Difficulty: {difficulty}. Total marks: {total}. "
                  f"Exam language: {lang}.\nLessons:\n" + "\n\n".join(f"### {l.get('en') or l.get('ar')} ({l.get('ar')})\n{(src or '')[:6000]}" for l, src in zip(lessons, sources)))
        try:
            import exam_models
            model = exam_models.pick(subject, grade, language, seed=accounts.now())
            if model:
                prompt += "\n\n" + exam_models.as_prompt(model)
        except Exception:
            model = None
        last: Exception = ExamError("no attempt")
        tin = tout = 0
        for attempt in range(3):
            text, a, b = await self.generate(EXAM_SYSTEM, prompt if not attempt else prompt + "\n\nYour previous answer was not valid: " + str(last)[:200] + ". Fix it.")
            tin, tout = tin + a, tout + b
            try:
                exam = validate(_json(text), float(total), strict=attempt < 2)
                break
            except (ValueError, KeyError, TypeError) as exc:
                last = exc
        else:
            self._charge(tin, tout)
            raise ExamError("ما قدرت حضّر المسابقة هلّق: " + str(last)[:160])
        self._charge(tin, tout)
        meta = {"grade": grade, "subject": subject, "lessons": [l.get("ar") or l.get("en") for l in lessons], "lesson_ids": [l.get("id") for l in lessons],
                "duration": duration, "difficulty": difficulty, "total": total, "language": language, "klass": klass, "owner": owner, "sheet": sheet,
                "model": (model or {}).get("id")}
        return self._save(exam, meta, sheet, sheet_pages)

    def _save(self, exam: Dict[str, Any], meta: Dict[str, Any], sheet: str, sheet_pages: int) -> Dict[str, Any]:
        now = accounts.now()
        with self.store.engine.begin() as c:
            eid = c.execute(insert(exams_t).values(title="…", meta=json.dumps(meta, ensure_ascii=False), exam="{}", layout="{}", students="[]", created_at=now)).inserted_primary_key[0]
            exam["id"] = str(eid)
            exam["title"] = (f"مسابقة رقم {eid} — الصف {meta.get('grade')} — {meta.get('subject')}" + (" (خارجية)" if meta.get("external") else "")
                             + (f" — {exam['title']}" if exam["title"] else ""))
            lay = S.layout(exam, sheet, sheet_pages or auto_pages(exam))
            c.execute(update(exams_t).where(exams_t.c.id == eid).values(title=exam["title"][:200], exam=json.dumps(exam, ensure_ascii=False), layout=json.dumps(lay)))
        return self.get(eid)

    # ---------------- an exam the teacher brings (his own paper, or ours edited in Word) ----------------
    async def import_exam(self, paper: Tuple[str, bytes, str], scheme: Optional[Tuple[str, bytes, str]], grade: int, subject: str,
                          language: str = "ar", klass: str = "", owner: str = "", sheet: str = "lined", sheet_pages: int = 0) -> Dict[str, Any]:
        """Read the teacher's exam paper (PDF, Word or photo) and its marking scheme, and turn them into an exam Nabil can
        print answer sheets for and grade, exactly as written by the teacher."""
        self._guard()
        papers = paper if isinstance(paper, list) else [paper]              # several photos of the pages, from a phone
        parts: List[Any] = ["THE EXAM PAPER" + (f" ({len(papers)} pages, in order)" if len(papers) > 1 else "") + ":"]
        for p in papers[:12]:
            parts += _doc_parts(*p)
        if scheme:
            parts += ["THE MARKING SCHEME (أسس التصحيح) written by the teacher:"] + _doc_parts(*scheme)
        else:
            raise ExamError("ارفع ملف أسس التصحيح مع المسابقة؛ لا يمكن استيرادها من دون السلم الأصلي.")
        last: Exception = ExamError("no attempt")
        tin = tout = 0
        for attempt in range(2):
            text, a, b = await self.vision(IMPORT_SYSTEM, parts if not attempt else parts + ["Your previous answer was not valid: " + str(last)[:200] + ". Fix it."])
            tin, tout = tin + a, tout + b
            raw = None
            try:
                raw = _json(text)
            except (ValueError, KeyError, TypeError):
                pass
            if isinstance(raw, dict) and raw.get("unclear"):                 # say what to fix before anything is saved
                self._charge(tin, tout)
                what = "، ".join(str(x) for x in raw["unclear"][:4])
                raise ExamError("ما حفظت المسابقة لأنو في شي مش واضح: " + what + ". "
                                + (str(raw.get("advice") or "").strip() or "صوّرها من فوق، دغري، بضو منيح وبلا ظلّ أو لمعة، وكل الورقة بالصورة.")
                                + " وبعدين ارفعها من جديد.")
            try:
                raw = _json(text)
                total = q4(raw.get("total") or 0) or q4(sum(float(q.get("marks") or sum(float(p.get("marks") or 0) for p in q.get("scheme") or [])) for q in raw.get("questions") or []))
                exam = validate(raw, float(total))
                break
            except (ValueError, KeyError, TypeError) as exc:
                last = exc
        else:
            self._charge(tin, tout)
            raise ExamError("ما قدرت إقرا المسابقة: " + str(last)[:160] + ". جرّب ملف أوضح (PDF أو Word).")
        self._charge(tin, tout)
        meta = {"grade": grade, "subject": subject, "lessons": [], "lesson_ids": [], "duration": 0, "difficulty": "", "total": total,
                "language": language, "klass": klass, "owner": owner, "sheet": sheet, "external": True,
                "scheme_by_nabil": bool(raw.get("scheme_written_by_nabil")) or not scheme}
        return self._save(exam, meta, sheet, sheet_pages)

    def get(self, eid: int) -> Dict[str, Any]:
        with self.store.engine.connect() as c:
            r = c.execute(select(exams_t).where(exams_t.c.id == int(eid))).mappings().first()
        if not r:
            raise ExamError("ما في مسابقة بهالرقم.")
        return {"id": r["id"], "title": r["title"], "meta": json.loads(r["meta"]), "exam": json.loads(r["exam"]), "layout": json.loads(r["layout"]),
                "students": json.loads(r["students"] or "[]"), "created_at": r["created_at"].isoformat() if r["created_at"] else ""}

    def delete(self, eid: int) -> None:
        """Remove an exam the teacher does not want (with its gradings) from «مسابقاتي»."""
        self.get(eid)
        with self.store.engine.begin() as c:
            c.execute(exam_batches.delete().where(exam_batches.c.exam_id == int(eid)))
            c.execute(exams_t.delete().where(exams_t.c.id == int(eid)))

    def list(self) -> List[Dict[str, Any]]:
        with self.store.engine.connect() as c:
            rows = c.execute(select(exams_t.c.id, exams_t.c.title, exams_t.c.meta, exams_t.c.students, exams_t.c.created_at).order_by(exams_t.c.id.desc())).mappings().all()
            graded = {r["exam_id"]: r["n"] for r in c.execute(select(exam_batches.c.exam_id, exam_batches.c.id.label("n")).where(exam_batches.c.status == "done")).mappings()}
        return [{"id": r["id"], "title": r["title"], "meta": json.loads(r["meta"]), "students": len(json.loads(r["students"] or "[]")),
                 "graded": r["id"] in graded, "created_at": r["created_at"].isoformat() if r["created_at"] else ""} for r in rows]

    def set_students(self, eid: int, text: str, klass: str = "") -> List[Dict[str, Any]]:
        """One line per student: «15 محمد عمر» or «محمد عمر 15» (number and name, any order)."""
        out, used = [], set()
        for line in str(text or "").splitlines():
            line = line.strip()
            if not line:
                continue
            m = re.search(r"\d+", line.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")))
            num = int(m.group()) if m else None
            name = re.sub(r"[\d٠-٩]+", "", line).strip(" -–—.:،,\t")
            if not name:
                continue
            if num is None or num in used or num > 999:
                num = max([s["number"] for s in out] + [0]) + 1
            used.add(num)
            out.append({"key": "s" + str(num), "number": num, "name": name[:80], "klass": klass[:40]})
        if len(out) > 120:
            raise ExamError("أكتر من 120 طالب.")
        with self.store.engine.begin() as c:
            c.execute(update(exams_t).where(exams_t.c.id == int(eid)).values(students=json.dumps(out, ensure_ascii=False)))
        return out

    # ---------------- grading the scanned sheets ----------------
    def start_grading(self, eid: int, data: bytes, name: str) -> int:
        self.get(eid)
        with self.store.engine.begin() as c:
            bid = c.execute(insert(exam_batches).values(exam_id=int(eid), status="running", progress="عم إقرا الأوراق…", results="[]", created_at=accounts.now())).inserted_primary_key[0]
        return bid

    def batch(self, bid: int, with_pdf: bool = False) -> Dict[str, Any]:
        cols = [exam_batches.c.id, exam_batches.c.exam_id, exam_batches.c.status, exam_batches.c.progress, exam_batches.c.results] + ([exam_batches.c.graded_pdf] if with_pdf else [])
        with self.store.engine.connect() as c:
            r = c.execute(select(*cols).where(exam_batches.c.id == int(bid))).mappings().first()
        if not r:
            raise ExamError("ما في تصحيح بهالرقم.")
        out = {"id": r["id"], "exam_id": r["exam_id"], "status": r["status"], "progress": r["progress"], "results": json.loads(r["results"] or "[]")}
        if with_pdf:
            out["pdf"] = r["graded_pdf"]
        return out

    def _progress(self, bid: int, **values) -> None:
        with self.store.engine.begin() as c:
            c.execute(update(exam_batches).where(exam_batches.c.id == int(bid)).values(**values))

    async def grade(self, bid: int, eid: int, data: bytes, name: str) -> None:
        """Read every scanned page, mark it, write the red pen. Runs in the background; batch() shows the progress."""
        try:
            ex = self.get(eid)
            exam, lay, students = ex["exam"], ex["layout"], ex["students"]
            by_key = {s["key"]: s for s in students}
            by_num = {s["number"]: s for s in students}
            pages = O.pages_from_upload(data, name)
            if not pages:
                raise ExamError("ما قدرت إفتح الملف. ابعت PDF أو صورة.")
            sheets: Dict[str, Dict[str, Any]] = {}
            problems = []
            last_front = None
            for i, g in enumerate(pages, 1):
                self._progress(bid, progress=f"عم إقرا الصفحة {i} من {len(pages)}…")
                flat = O.straighten(g)
                if flat is None and float((g < 140).mean()) < 0.004:
                    continue                                    # the empty back of an odd last page (duplex scan): skip quietly
                if flat is None:
                    problems.append(f"الصفحة {i}: ما لقيت المربعات السودا بالزوايا (صوّرها كاملة ومستقيمة).")
                    continue
                qr = O.read_qr(flat)
                if not qr:
                    problems.append(f"الصفحة {i}: ما قدرت إقرا الرمز.")
                    continue
                page_no = qr["page"]
                if not 1 <= page_no <= len(lay["pages"]):
                    problems.append(f"الصفحة {i}: رقم صفحة غريب.")
                    continue
                read = O.read_page(flat, lay, page_no)
                key = qr["student"]
                if key == "blank":
                    if page_no == 1:
                        num = read.get("number")
                        if num is not None:
                            key = by_num[num]["key"] if num in by_num else f"n{num}"
                        else:                                   # an extra sheet without the number: it follows its owner's pages
                            key = last_front or f"unknown{i}"
                        last_front = key
                    else:                                       # the back of a sheet comes right after its front (duplex scan)
                        key = last_front or f"unknown{i}"
                sh = sheets.setdefault(key, {"pages": {}, "read": {"mcq": {}, "boxes": {}}, "extra": 0})
                if page_no == 1 and 1 in sh["pages"]:
                    sh["extra"] += 1                            # an extra sheet asked during the exam: added, never replacing
                if sh["extra"] and (page_no > 1 or 1 in sh["pages"]):
                    slot = 100 * sh["extra"] + page_no
                    sh["pages"][slot] = flat
                    sh["read"]["boxes"].update({f"{k}_x{sh['extra']}": v for k, v in read["boxes"].items()})
                    continue
                sh["pages"][page_no] = flat
                if page_no == 1:
                    sh["read"]["mcq"] = read["mcq"]
                    sh["number"] = read.get("number")
                sh["read"]["boxes"].update(read["boxes"])
            results, red_pages = [], []
            qs = {q["id"]: q for q in exam["questions"]}
            marks = await self._mark_class(bid, exam, sheets)
            for n, (key, sh) in enumerate(sorted(sheets.items(), key=lambda kv: (by_key.get(kv[0], {}).get("number") or 9999, kv[0])), 1):
                st = by_key.get(key) or {"key": key, "name": "طالب غير معروف" + (f" (رقم {sh.get('number')})" if sh.get("number") is not None else ""), "number": sh.get("number")}
                mcq = {}
                for qid, r in sh["read"]["mcq"].items():
                    q = qs[qid]
                    ok = r["status"] == "ok" and r["choice"] == q["key"]
                    mcq[qid] = {"choice": r["choice"], "status": r["status"], "key": q["key"], "correct": ok, "mark": q["marks"] if ok else 0.0, "out_of": q["marks"]}
                written = marks[key]
                total = q4(sum(v["mark"] for v in mcq.values()) + sum((v["mark"] or 0) for v in written.values()))
                review = [qs[k]["label"] for k, v in written.items() if v.get("review")] + [qs[k]["label"] for k, v in mcq.items() if v["status"] == "multiple"]
                missing = sorted(set(range(1, len(lay["pages"]) + 1)) - set(sh["pages"]))
                extra_pages = len([p for p in sh["pages"] if p > 100])
                res = {"key": key, "name": st["name"], "number": st.get("number"), "total": total, "out_of": exam_total(exam),
                       "mcq": mcq, "written": {k: {kk: vv for kk, vv in v.items() if kk != "crop"} for k, v in written.items()},
                       "review": review, "missing_pages": missing, "extra_pages": extra_pages}
                results.append(res)
                for p in sorted(sh["pages"]):
                    red_pages.append(O.red_pen(sh["pages"][p], lay, p, res, (total, exam_total(exam)) if p == 1 else None) if p <= 100
                                     else __import__("cv2").cvtColor(sh["pages"][p], __import__("cv2").COLOR_GRAY2BGR))
            pdf = O.pdf_from_images(red_pages) if red_pages else None
            self._progress(bid, status="done", progress=("خلص التصحيح." + (" ملاحظات: " + " ".join(problems) if problems else ""))[:200],
                           results=json.dumps(results, ensure_ascii=False), graded_pdf=pdf)
        except Exception as exc:
            self._progress(bid, status="failed", progress=("تعذّر التصحيح: " + str(getattr(exc, "message", exc)))[:200])

    async def _mark_class(self, bid: int, exam: Dict[str, Any], sheets: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
        """The handwriting of every copy, a few copies together (the cheaper, slower tier is used). One budget for the whole class; all
        the pages of one student are one copy, whatever their number."""
        import asyncio as _aio
        top, gate = ai_meter.METER.get(), _aio.Semaphore(TOGETHER)
        if top is not None and self._economical():
            top.copies, top.done, top.budget = len(sheets), 0, sum(COPY_BUDGET * weight(len(sh["pages"])) for sh in sheets.values())
            top.pages = [range(len(sh["pages"])) for sh in sheets.values()]
        ready = []

        async def one(key, sh):
            async with gate:
                if top is not None:
                    ai_meter.METER.set(ai_meter.Meter(parent=top))            # this task's own context
                out = await self._mark_written(exam, sh["read"]["boxes"])
            ready.append(key)
            if top is not None:
                top.done = len(ready)
            self._progress(bid, progress=f"عم صحّح… خلص {len(ready)} من {len(sheets)}")
            return key, out
        return dict(await _aio.gather(*[_aio.create_task(one(k, sh)) for k, sh in sheets.items()]))

    async def _mark_written(self, exam: Dict[str, Any], boxes: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
        """Handwritten answers: Gemini reads each box against the marking scheme; empty boxes get 0 with no AI call."""
        if any(k.startswith("__free") for k in boxes):
            return await self._mark_free(exam, boxes)
        out, todo = {}, []
        for q in exam["questions"]:
            if q["type"] == "mcq":
                continue
            b = boxes.get(q["id"])
            if b is None:
                out[q["id"]] = {"mark": None, "review": True, "note": "الصفحة ناقصة"}
            elif b["empty"]:
                out[q["id"]] = {"mark": 0.0, "review": False, "note": "فارغ"}
            else:
                todo.append(q)
        if not todo:
            return out
        self._guard()
        def build(qs):
            parts: List[Any] = []
            for q in qs:
                parts.append(f"\n=== {q['id']} — {q['label']} ({q['marks']} marks)\nQUESTION: {q['stem']}\n" +
                             "".join(f"{p['label']}) {p['text']}\n" for p in q.get("parts") or []) +
                             f"MODEL ANSWER: {q.get('answer', '')}\nMARKING SCHEME (أسس التصحيح): " + json.dumps(q["scheme"], ensure_ascii=False) +
                             "\nTHE STUDENT'S HANDWRITTEN ANSWER (image):")
                parts.append(("image/jpeg", O.jpg(boxes[q["id"]]["crop"], 85)))
            return parts
        system = (READ_LIKE_A_TEACHER + "You mark a Lebanese school exam like a fair, careful teacher, following the marking scheme point by point. Read the student's "
                  "handwriting in each image. Give marks in quarters (0.25) from 0 to the question's marks; partial credit only as the scheme "
                  "allows. If you cannot read the writing with confidence, set readable=false and do not guess a mark. Output ONLY JSON: "
                  '{"answers": [{"id": str, "readable": bool, "mark": number|null, "points": [number], "note": "very short reason in Arabic"}]}')

        def mark_of(q, a):
            """The mark in quarters, or None when this reading cannot be used."""
            if not a or not a.get("readable", True) or a.get("mark") is None:
                return None
            try:
                return max(0.0, min(float(q["marks"]), q4(a["mark"])))
            except (TypeError, ValueError):
                return None

        def done(q, a, mark):
            return {"mark": mark, "review": False, "note": str((a or {}).get("note") or "")[:160]}

        if self._economical():
            import asyncio as _aio
            t0 = self._spent()
            parts = build(todo)
            one, two = await _aio.gather(self._ask_marker(system, parts, 0), self._ask_marker(system, parts, 1))
            hard = []
            for q in todo:
                x, y = mark_of(q, one.get(q["id"])), mark_of(q, two.get(q["id"]))
                if x is not None and x == y:
                    out[q["id"]] = done(q, one[q["id"]], x)
                else:
                    hard.append(q)
            self._count(len(todo), len(hard))
            strong = await self._ask_marker(system, build(hard)) if hard and self._may_go_up(len(hard), self._spent() - t0) else {}
            for q in hard:
                qid = q["id"]
                z = mark_of(q, strong.get(qid))
                seen = [m for m in (mark_of(q, one.get(qid)), mark_of(q, two.get(qid))) if m is not None]
                if z is not None and (z in seen or not seen):           # the strong reading confirms one of the two (or both were unusable)
                    out[qid] = done(q, strong[qid], z)
                else:
                    marks = sorted(set(seen + ([z] if z is not None else [])))
                    out[qid] = {"mark": None, "review": True, "note": ("القراءات مختلفة: " + " / ".join(fmt_q(m) for m in marks)) if marks else "بحاجة لمراجعة الأستاذ"}
            return out
        got = await self._ask_marker(system, build(todo))
        for q in todo:
            a = got.get(q["id"])
            m = mark_of(q, a)
            out[q["id"]] = done(q, a, m) if m is not None else {"mark": None, "review": True, "note": (a or {}).get("note") or "بحاجة لمراجعة الأستاذ"}
        return out

    def _economical(self) -> bool:
        return self.economy is not None and (GRADE_MODE.get() or os.getenv("NABIL_GRADE_MODE", "economy")).strip().lower() != "strong"

    @staticmethod
    def _spent() -> float:
        m = ai_meter.METER.get()
        return m.total_usd if m is not None else 0.0

    @staticmethod
    def _may_go_up(n: int, light: float) -> bool:
        """The class has ONE budget (COPY_BUDGET × its copies, 30 students = 1.2 $ of cost = 2.4 $ paid at most). An open exercise goes to
        the third marker only while the copies still waiting keep enough for their own two readings; otherwise the teacher decides it."""
        m = ai_meter.METER.get()
        m = m.parent if m is not None and m.parent is not None else m
        if m is None or m.budget is None:
            return True
        each = max(light or m.total_usd / max(m.done + 1, 1) * 0.6, 0.01)                     # what the two readings of a copy cost here
        if m.total_usd + (m.copies - m.done - 1) * each + THIRD_USD <= m.budget:
            return True
        m.left_to_teacher += n
        return False

    @staticmethod
    def _count(total: int, hard: int) -> None:
        m = ai_meter.METER.get()
        m = m.parent if m is not None and m.parent is not None else m
        if m is not None:
            m.exercises += total
            m.escalated += hard

    async def _ask_marker(self, system: str, parts: List[Any], which: Optional[int] = None) -> Dict[str, Any]:
        """One independent reading: {exercise id: answer}; {} when the marker failed (then the others decide, or the teacher).
        which = 0 | 1: the economical markers; None: the strong one."""
        try:
            text, tin, tout = await (self.grader(system, parts) if which is None else self.economy(system, parts, which))
            self._charge(tin, tout)
            return {a.get("id"): a for a in (_json(text).get("answers") or []) if isinstance(a, dict)}
        except Exception:
            logger.warning("marker %s failed", "strong" if which is None else which, exc_info=True)
            return {}

    async def _mark_free(self, exam: Dict[str, Any], boxes: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
        """The free sheet: all its written pages read at once; Gemini finds each exercise by the student's own headings
        («تمرين 1»…) and marks it against the scheme. Not found or unreadable -> for the teacher to check, never guessed."""
        qs = [q for q in exam["questions"] if q["type"] != "mcq"]
        def order(k):                                       # first sheet page by page, then each extra sheet page by page
            base, _, x = k.partition("_x")
            return (int(x or 0), int(base.replace("__free", "") or 0))
        keys = [k for k in sorted((k for k in boxes if k.startswith("__free")), key=order) if not boxes[k]["empty"]]
        if not keys:
            return {q["id"]: {"mark": 0.0, "review": False, "note": "فارغ", "out_of": q["marks"]} for q in qs}
        self._guard()
        def build(subset):
            parts: List[Any] = ["THE EXERCISES OF THE EXAM:"]
            for q in subset:
                parts.append(f"\n=== {q['id']} — {q['label']} ({q['marks']} marks)\nQUESTION: {q['stem']}\n" +
                             "".join(f"{p['label']}) {p['text']}\n" for p in q.get("parts") or []) +
                             f"MODEL ANSWER: {q.get('answer', '')}\nMARKING SCHEME (أسس التصحيح), point i = 0, 1, 2…: "
                             + json.dumps([{"i": i, **p} for i, p in enumerate(q["scheme"])], ensure_ascii=False))
            if len(subset) < len(qs):
                parts.append("\n(Mark ONLY the exercises listed above; the student's sheet also holds other exercises: ignore them.)")
            parts.append(f"\nTHE STUDENT'S HANDWRITTEN ANSWER SHEET: {len(keys)} image(s), image 1, image 2… in order. Each writing line "
                           "is numbered in the left margin (1, 2, 3… from the top of each image):")
            return parts + pictures
        pictures = [("image/jpeg", O.jpg(O.numbered(boxes[k]["crop"]), 85)) for k in keys]
        heights = {k: boxes[k]["crop"].shape[0] for k in keys}
        system = (READ_LIKE_A_TEACHER +
                  "You mark a Lebanese school exam like a strict, fair teacher with a red pen, point by point of each marking scheme. "
                  "The student wrote all exercises on ruled pages, with headings like «Exercise 2» / «تمرين 2». For EVERY scheme point of "
                  "EVERY exercise: first copy the decisive thing the student wrote for that step (\"wrote\": his result or property, 10 words at most), then compare it with the model "
                  "answer. A step whose result differs from the model answer is WRONG (0 for that point), even if the method looks close; "
                  "a justification point needs the property actually written; a correct result reached by a wrong step is not ok. Never "
                  "give a point for something not written. If you cannot read a step with confidence, verdict \"unclear\" (never guess). "
                  "Give where the step is written: the image number and the LINE number printed in its left margin. "
                  "Output ONLY JSON: {\"answers\": [{\"id\": str, \"found\": bool, \"points\": [{\"i\": int, \"verdict\": "
                  "\"ok\"|\"partial\"|\"wrong\"|\"missing\"|\"unclear\", \"earned\": number (quarters, 0..that point's marks), "
                  "\"wrote\": str, \"img\": int, \"line\": int, \"note\": \"empty when ok; else very short, in English, ASCII only, e.g. should be 2a/3b\"}]}]}")
        import asyncio as _aio
        if self._economical():
            t0 = self._spent()
            parts = build(qs)
            first, second = await _aio.gather(self._ask_marker(system, parts, 0), self._ask_marker(system, parts, 1))
            hard = [q for q in qs if not _settled(q, first.get(q["id"]), second.get(q["id"]))]
            self._count(len(qs), len(hard))
            # Both economical markers down: the strong one twice, exactly as before. Otherwise once, on the open exercises only.
            if not first and not second:
                if not self._may_go_up(2 * len(qs), self._spent() - t0):
                    return {q["id"]: _score_points(q, None, keys, heights) for q in qs}
                first, second = await _aio.gather(self._ask_marker(system, parts), self._ask_marker(system, parts))
                return {q["id"]: _score_points(q, _agree(q, first.get(q["id"]), second.get(q["id"])), keys, heights) for q in qs}
            strong = await self._ask_marker(system, build(hard)) if hard and self._may_go_up(len(hard), self._spent() - t0) else {}
            ids = {q["id"] for q in hard}
            return {q["id"]: _score_points(q, _decide(q, first.get(q["id"]), second.get(q["id"]), strong.get(q["id"])) if q["id"] in ids
                                           else first[q["id"]], keys, heights) for q in qs}
        parts = build(qs)
        first, second = await _aio.gather(self._ask_marker(system, parts), self._ask_marker(system, parts))     # marked twice, independently: where they differ, the teacher decides
        return {q["id"]: _score_points(q, _agree(q, first.get(q["id"]), second.get(q["id"])), keys, heights) for q in qs}

    def set_mark(self, bid: int, key: str, qid: str, mark: float) -> Dict[str, Any]:
        """The teacher changes a mark (quarters); the total is recomputed. (The red-pen PDF shows the AI's marks.)"""
        b = self.batch(bid)
        ex = self.get(b["exam_id"])
        q = {q["id"]: q for q in ex["exam"]["questions"]}.get(qid)
        if not q:
            raise ExamError("سؤال غير موجود.")
        mark = max(0.0, min(float(q["marks"]), q4(mark)))
        for r in b["results"]:
            if r["key"] == key:
                part = r["mcq"] if qid in r["mcq"] else r["written"]
                part.setdefault(qid, {})["mark"] = mark
                part[qid]["review"] = False
                part[qid]["teacher"] = True
                r["total"] = q4(sum(v.get("mark") or 0 for v in r["mcq"].values()) + sum(v.get("mark") or 0 for v in r["written"].values()))
                r["review"] = [x for x in r["review"] if x != q["label"]]
        self._progress(bid, results=json.dumps(b["results"], ensure_ascii=False))
        return self.batch(bid)


def _point_score(p: Optional[Dict[str, Any]], full: float) -> float:
    v = str((p or {}).get("verdict") or "missing")
    if v == "ok":
        return full
    if v == "partial":
        try:
            return max(0.0, min(full, q4((p or {}).get("earned") or 0)))
        except (TypeError, ValueError):
            return 0.0
    return -1.0 if v == "unclear" else 0.0


def _agree(q: Dict[str, Any], a: Optional[Dict[str, Any]], b: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Two independent markings of the same exercise: a point keeps its mark only if both gave the same; otherwise it goes
    to the teacher («? teacher»), with both readings in the note."""
    if not a or not b:
        return a or b
    if (a.get("found") is False) != (b.get("found") is False):
        return {**a, "found": True, "points": [{**p, "verdict": "unclear", "note": "check this exercise"} for p in (a.get("points") or b.get("points") or [])]}
    def by_i(x):
        out = {}
        for p in x.get("points") or []:
            try:
                out[int(p.get("i"))] = p
            except (TypeError, ValueError):
                pass
        return out
    pa, pb = by_i(a), by_i(b)
    pts = []
    for i, sp in enumerate(q["scheme"]):
        x, y = pa.get(i), pb.get(i)
        sx, sy = _point_score(x, float(sp["marks"])), _point_score(y, float(sp["marks"]))
        base = dict(x or y or {"i": i})
        if not (x or {}).get("line") and (y or {}).get("line"):
            base.update(img=y.get("img"), line=y.get("line"))
        if sx == sy:
            pts.append(base)
        else:
            show = lambda s: "?" if s < 0 else fmt_q(s)
            pts.append({**base, "i": i, "verdict": "unclear", "note": f"check: {show(sx)} or {show(sy)}"})
    return {**a, "found": True, "points": pts}


def _scores(q: Dict[str, Any], a: Optional[Dict[str, Any]]) -> Optional[List[float]]:
    """One reading of an exercise as a list of marks, point by point (-1 = it could not read that step); None = no reading."""
    if not a:
        return None
    if a.get("found") is False:
        return [0.0] * len(q["scheme"])
    by_i = {}
    for p in a.get("points") or []:
        try:
            by_i[int(p.get("i"))] = p
        except (TypeError, ValueError):
            continue
    return [_point_score(by_i.get(i), float(sp["marks"])) for i, sp in enumerate(q["scheme"])]


def weight(pages: int) -> float:
    """A copy of up to 6 pages is one copy; each page more adds a tenth (its picture and its writing)."""
    return 1.0 + 0.1 * max(0, int(pages) - 6)


def _settled(q: Dict[str, Any], a: Optional[Dict[str, Any]], b: Optional[Dict[str, Any]]) -> bool:
    """Two economical readings settle an exercise alone only if both found it, read every step and gave the same marks.
    «Not found» means a zero for the student: never on the economical markers' word alone."""
    if not a or not b or a.get("found") is False or b.get("found") is False:
        return False
    x, y = _scores(q, a), _scores(q, b)
    return x == y and min(x, default=0) >= 0


def _decide(q: Dict[str, Any], a: Optional[Dict[str, Any]], b: Optional[Dict[str, Any]], s: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The strong marker on an open exercise. A step is settled when the strong reading agrees with at least one of the others;
    if it stands alone, or cannot read the step, the teacher decides — never a guess."""
    if not s:
        return _agree(q, a, b) if a and b else None             # no third reading: as two readings, or the teacher
    ss, others = _scores(q, s), [r for r in (_scores(q, a), _scores(q, b)) if r is not None]
    if s.get("found") is False and all((r or {}).get("found") is False for r in (a, b) if r):
        return s
    by, place = {}, {}
    for r in (b, a, s):                                         # where the step is written: the strong reading's place first
        for p in (r or {}).get("points") or []:
            try:
                i = int(p.get("i"))
            except (TypeError, ValueError):
                continue
            place[i] = {**place.get(i, {}), **{k: p[k] for k in ("img", "line", "y") if p.get(k) is not None}}
            if r is s:
                by[i] = p
    pts = []
    show = lambda v: "?" if v < 0 else fmt_q(v)
    for i in range(len(q["scheme"])):
        base = {**place.get(i, {}), **by.get(i, {"verdict": "missing"}), "i": i}      # the verdict is always the strong reading's own
        if ss[i] >= 0 and any(r[i] == ss[i] for r in others):
            pts.append(base)
        else:
            alt = [r[i] for r in others if r[i] != ss[i]][:1]
            pts.append({**base, "verdict": "unclear", "note": f"check: {show(ss[i])}" + (f" or {show(alt[0])}" if alt else "")})
    return {**s, "found": True, "points": pts}


def fmt_q(m: float) -> str:
    return "%g" % q4(m)


def _score_points(q: Dict[str, Any], a: Optional[Dict[str, Any]], keys: List[str], heights: Optional[Dict[str, int]] = None) -> Dict[str, Any]:
    """The exercise's mark = the sum of its scheme points as judged one by one (computed here, not trusted from the model),
    with where each point sits on the sheet for the red pen. An unclear point goes to the teacher, never guessed."""
    if not a:
        return {"mark": None, "review": True, "note": "بحاجة لمراجعة الأستاذ", "out_of": q["marks"]}
    if a.get("found") is False:
        return {"mark": 0.0, "review": False, "note": "ما لقيت الحل", "out_of": q["marks"], "at": []}
    by_i = {}
    for p in a.get("points") or []:
        try:
            by_i[int(p.get("i"))] = p
        except (TypeError, ValueError):
            continue
    total, unclear, at, missing = 0.0, False, [], []
    for i, sp in enumerate(q["scheme"]):
        p = by_i.get(i) or {"verdict": "missing"}
        v = str(p.get("verdict") or "missing")
        full = float(sp["marks"])
        if v == "ok":
            got = full
        elif v == "partial":
            got = max(0.0, min(full, q4(p.get("earned") or 0)))
        elif v == "unclear":
            got, unclear = 0.0, True
        else:
            got = 0.0
        total += got
        try:
            img = int(p.get("img") or 0)
            if p.get("line") is not None and heights and 1 <= img <= len(keys):
                y = (S.LINE_DY * int(p["line"]) - 25) / float(heights[keys[img - 1]])
            else:
                y = float(p.get("y"))
        except (TypeError, ValueError, KeyError):
            img, y = 0, -1
        note = "" if v == "ok" else re.sub(r"[^ -~]", "", str(p.get("note") or "")).strip()[:34]
        if 1 <= img <= len(keys) and 0 <= y <= 1 and v != "missing":
            at.append({"box": keys[img - 1], "y": y, "verdict": v, "got": got, "of": full, "note": note})
        elif v != "missing" and at:                           # no place given: just under the previous step of this exercise
            at.append({"box": at[-1]["box"], "y": min(0.995, at[-1]["y"] + 0.03), "verdict": v, "got": got, "of": full, "note": note})
        elif v == "missing":                                  # not written at all: shown under the exercise's last marked line
            short = re.sub(r"[^ -~]", "", str(sp.get("point") or "")).strip()[:28]
            missing.append({"verdict": "missing", "got": 0.0, "of": full, "note": "missing: " + (short or "a step")})
    if missing and at:
        last = max(at, key=lambda a: (keys.index(a["box"]), a["y"]))
        for k, m_ in enumerate(missing):
            at.append({**m_, "box": last["box"], "y": min(0.995, last["y"] + 0.035 * (k + 1))})
    wrong = [str(by_i.get(i, {}).get("note") or "") for i in range(len(q["scheme"])) if str(by_i.get(i, {}).get("verdict")) in ("wrong", "missing")]
    return {"mark": q4(total), "review": unclear, "out_of": q["marks"], "at": at,
            "note": ("فيه خطوة مش واضحة — للأستاذ. " if unclear else "") + "; ".join(x for x in wrong if x)[:160]}


def exam_total(exam: Dict[str, Any]) -> float:
    return q4(sum(q["marks"] for q in exam["questions"]))


def link_key(secret: str, eid: int) -> str:
    """A key in print links (they open in a new tab, where the teacher's code cannot be sent)."""
    return hmac.new((secret or "nabil").encode(), f"exam:{eid}".encode(), hashlib.sha256).hexdigest()[:20]


def csv_marks(exam: Dict[str, Any], results: List[Dict[str, Any]]) -> str:
    qs = exam["questions"]
    head = ["الرقم", "الاسم"] + [q["label"] for q in qs] + ["المجموع", "بحاجة لمراجعة"]
    rows = [",".join(head)]
    for r in results:
        cells = [str(r.get("number") or ""), '"' + str(r["name"]).replace('"', "'") + '"']
        for q in qs:
            v = (r["mcq"] if q["type"] == "mcq" else r["written"]).get(q["id"], {})
            cells.append("" if v.get("mark") is None else O.fmt(v["mark"]))
        cells += [O.fmt(r["total"]), '"' + " ".join(r["review"]) + '"']
        rows.append(",".join(cells))
    return "﻿" + "\n".join(rows)
