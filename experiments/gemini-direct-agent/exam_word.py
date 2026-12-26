"""The exam as a Word file the teacher can edit (python-docx, free): the question paper and the marking scheme.
Formulas are written as plain editable text (x², 3/4, √x, ×, ≤ …) so the teacher can change any number in Word."""
from __future__ import annotations

import io
import re
from typing import Any, Dict

import exam_omr as O
import exam_print as P
import exam_sheets as S

_SUP = str.maketrans("0123456789+-=()nxi", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿˣⁱ")
_SUB = str.maketrans("0123456789+-=()", "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎")
_SYM = {"times": "×", "div": "÷", "cdot": "·", "pm": "±", "mp": "∓", "leq": "≤", "le": "≤", "geq": "≥", "ge": "≥", "neq": "≠", "ne": "≠",
        "approx": "≈", "infty": "∞", "pi": "π", "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "Delta": "Δ", "theta": "θ",
        "lambda": "λ", "mu": "μ", "sigma": "σ", "omega": "ω", "Omega": "Ω", "rightarrow": "→", "to": "→", "Rightarrow": "⇒",
        "leftarrow": "←", "Leftrightarrow": "⇔", "in": "∈", "notin": "∉", "subset": "⊂", "cup": "∪", "cap": "∩", "emptyset": "∅",
        "mathbb{R}": "ℝ", "mathbb{N}": "ℕ", "mathbb{Z}": "ℤ", "mathbb{Q}": "ℚ", "angle": "∠", "perp": "⊥", "parallel": "∥",
        "degree": "°", "circ": "°", "ldots": "…", "dots": "…", "quad": " ", "qquad": "  ", ",": " ", ";": " ", "!": ""}


def _group(s: str, i: int):
    """The {…} group starting at s[i] (or one character): (content, next index)."""
    if i < len(s) and s[i] == "{":
        depth, j = 0, i
        while j < len(s):
            depth += 1 if s[j] == "{" else -1 if s[j] == "}" else 0
            if depth == 0:
                return s[i + 1:j], j + 1
            j += 1
        return s[i + 1:], len(s)
    return (s[i], i + 1) if i < len(s) else ("", i)


def latex_text(t: str) -> str:
    s = re.sub(r"\\\\(?=[A-Za-z])", r"\\", str(t or ""))         # \\circ (escaped twice) → \circ
    for k in sorted([k for k in _SYM if "{" in k], key=len, reverse=True):
        s = s.replace("\\" + k, _SYM[k])
    out, i = [], 0
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s):
            m = re.match(r"[A-Za-z]+|.", s[i + 1:])
            name = m.group(0); i += 1 + len(name)
            if name in ("frac", "dfrac", "tfrac"):
                a, i = _group(s, i); b, i = _group(s, i)
                a, b = latex_text(a), latex_text(b)
                wrap = lambda x: x if re.fullmatch(r"[\w.²³]+", x) else f"({x})"
                out.append(f"{wrap(a)}/{wrap(b)}")
            elif name == "sqrt":
                n = ""
                if i < len(s) and s[i] == "[":
                    j = s.index("]", i); n = s[i + 1:j]; i = j + 1
                a, i = _group(s, i); a = latex_text(a)
                out.append(({"3": "∛", "4": "∜"}.get(n, "√")) + (a if re.fullmatch(r"\w+", a) else f"({a})"))
            elif name in ("widehat", "hat"):
                a, i = _group(s, i)
                out.append(latex_text(a) + "\u0302")
            elif name in ("text", "mathrm", "mathbf", "textbf", "operatorname", "mathit", "vec", "overline", "boxed"):
                a, i = _group(s, i)
                out.append(latex_text(a) + ("⃗" if name == "vec" else ""))
            elif name in ("left", "right", "big", "Big", "displaystyle"):
                pass
            elif name in "()[]":
                pass                                          # \( \) \[ \]: math delimiters
            elif name in ("{", "}", "%", "$", "&", "#", "_"):
                out.append(name)
            else:
                out.append(_SYM.get(name, name))
            continue
        if c in "^_":
            if s[i + 1:i + 2] == "\\":                               # x^\circ: the superscript is a command
                m = re.match(r"\\[A-Za-z]+", s[i + 1:])
                a, i = (m.group(0), i + 1 + len(m.group(0))) if m else _group(s, i + 1)
                if a == "\\circ":
                    out.append("°"); continue
            else:
                a, i = _group(s, i + 1)
            a = latex_text(a)
            tr = a.translate(_SUP if c == "^" else _SUB)
            out.append(tr if all(ch not in "abcdefghjklmopqrstuvwyz" for ch in a) else (("^" if c == "^" else "_") + f"({a})"))
            continue
        if c in "{}$":
            i += 1
            continue
        out.append(c); i += 1
    return re.sub(r"[ \t]+", " ", "".join(out)).strip()


def _doc(ex: Dict[str, Any], what: str):
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml.ns import qn
    from docx.shared import Pt, Cm
    rtl = ex["meta"].get("language") not in ("en", "fr")
    doc = Document()
    sec = doc.sections[0]
    sec.page_height, sec.page_width = Cm(29.7), Cm(21)
    for side in ("left_margin", "right_margin", "top_margin", "bottom_margin"):
        setattr(sec, side, Cm(1.6))
    st = doc.styles["Normal"]; st.font.name = "Arial"; st.font.size = Pt(12)
    st.element.rPr.rFonts.set(qn("w:cs"), "Arial")

    def para(text="", bold=False, size=None, center=False):
        p = doc.add_paragraph()
        if rtl:
            pPr = p._p.get_or_add_pPr(); b = pPr.makeelement(qn("w:bidi"), {}); pPr.append(b)
        if center:
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER          # otherwise the paragraph starts at its own side (right in Arabic)
        if text:
            r = p.add_run(text); r.bold = bold
            if rtl:
                r._r.get_or_add_rPr().append(r._r.makeelement(qn("w:rtl"), {}))
            if size:
                r.font.size = Pt(size); r._r.get_or_add_rPr().append(r._r.makeelement(qn("w:szCs"), {qn("w:val"): str(size * 2)}))
            if bold:
                r._r.get_or_add_rPr().append(r._r.makeelement(qn("w:bCs"), {}))
        return p

    m, w = ex["meta"], P.W(ex)
    t = doc.add_table(rows=1, cols=3); t.style = "Table Grid"
    cells = [f"{w['school']}: ..................\n{w['grade']}: {m.get('grade')} {m.get('klass') or ''}",
             f"{what}\n{m.get('subject')} — {w['no']} {ex['id']}",
             f"{w['duration']}: {m.get('duration')} {w['min']}\n{w['total']}: {O.fmt(m.get('total', 20))}"]
    for c, txt in zip(t.rows[0].cells, cells):
        c.text = ""
        p = c.paragraphs[0]; p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r = p.add_run(txt); r.bold = True
    if rtl:
        tblPr = t._tbl.tblPr; tblPr.append(tblPr.makeelement(qn("w:bidiVisual"), {}))
    para()

    def figure(q):
        """The exercise's figure, as a picture in the Word file (drawn and checked by code)."""
        f = q.get("fig")
        if not f or not f.get("svg"):
            return
        try:
            import pymupdf
            d = pymupdf.open(stream=f["svg"].encode(), filetype="svg")
            png = d[0].get_pixmap(dpi=170).tobytes("png")
            doc.add_paragraph().alignment = WD_ALIGN_PARAGRAPH.CENTER
            doc.paragraphs[-1].add_run().add_picture(io.BytesIO(png), width=Cm(9))
        except Exception:
            pass
    para.figure = figure
    return doc, para


def paper_docx(ex: Dict[str, Any]) -> bytes:
    exam, w = ex["exam"], P.W(ex)
    doc, para = _doc(ex, w["exam"])
    for x in exam.get("instructions") or []:
        para(latex_text(x))
    para(w["howto"], bold=True)
    mcq = [q for q in exam["questions"] if q["type"] == "mcq"]
    if mcq:
        para(f"{w['part1']} ({O.fmt(sum(q['marks'] for q in mcq))} {w['marks']})", bold=True, size=13)
        for q in mcq:
            para(f"{q['label']}. {latex_text(q['stem'])}   ({O.fmt(q['marks'])})")
            para.figure(q)
            para("      " + "      ".join(f"{S.OPTS[k]}. {latex_text(o)}" for k, o in enumerate(q["options"])))
    for q in exam["questions"]:
        if q["type"] == "mcq":
            continue
        para(f"{q['label']} ({O.fmt(q['marks'])} {w['marks']})", bold=True, size=13)
        for line in latex_text(q["stem"]).split("\n"):
            para(line)
        para.figure(q)
        for p in q.get("parts") or []:
            para(f"{p['label']}) {latex_text(p['text'])}")
    para(w["end"], center=True)
    buf = io.BytesIO(); doc.save(buf); return buf.getvalue()


def scheme_docx(ex: Dict[str, Any]) -> bytes:
    exam, w = ex["exam"], P.W(ex)
    doc, para = _doc(ex, w["scheme"])
    mcq = [q for q in exam["questions"] if q["type"] == "mcq"]
    if mcq:
        para(w["sec1"], bold=True, size=13)
        for q in mcq:
            para(f"{q['label']}: {q['key']}   ({O.fmt(q['marks'])})")
    for q in exam["questions"]:
        if q["type"] == "mcq":
            continue
        para(f"{q['label']} ({O.fmt(q['marks'])} {w['marks']})", bold=True, size=13)
        para.figure(q)
        if q.get("answer"):
            para(w["sol"] + ":", bold=True)
            for line in latex_text(q["answer"]).split("\n"):
                para(line)
        for p in q["scheme"]:
            para(f"• {latex_text(p['point'])} — {O.fmt(p['marks'])}")
    buf = io.BytesIO(); doc.save(buf); return buf.getvalue()
