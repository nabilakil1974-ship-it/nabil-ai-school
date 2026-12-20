"""A lesson deck (plain data written by the AI) → a real, editable .pptx built here with python-pptx. No network, no cost.

Every slide: the NABIL AI header, the lesson's title, its number, and notes for the teacher. Arabic decks run right to left.
Charts and tables are native PowerPoint objects; scientific figures come from figures.py (each one checked before it is drawn).
A slide the data leaves incomplete is dropped; a deck that ends too thin raises DeckError, so nothing half-made is ever sold.
"""
from __future__ import annotations

import io
import math
import re
import zipfile
from typing import Any, Dict, List, Optional, Tuple

from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LABEL_POSITION, XL_LEGEND_POSITION
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Emu, Inches, Pt

import figures

BRAND = "NABIL AI"
MIN_SLIDES = 10
C = {k: RGBColor.from_string(v) for k, v in {"navy": "0B2545", "blue": "1769C2", "sky": "E6F0FB", "gold": "F2A93B", "cream": "FFF6E5", "green": "1E8E5A",
                                             "mint": "E4F5EC", "ink": "1B2A3D", "grey": "5C6B7E", "line": "C9D6E6", "white": "FFFFFF", "board": "123C34", "rose": "B5403A"}.items()}
W, H = 13.333, 7.5
T = {
    "ar": {"obj": "ماذا سنتعلّم اليوم؟", "hook": "فكّر معنا", "ans": "الجواب", "problem": "السؤال", "task": "المطلوب", "mat": "نحتاج", "time": "الوقت", "out": "الناتج", "exit": "سؤال الخروج",
           "sum": "خلاصة الدرس", "min": "دقيقة", "why": "لماذا؟", "grade": "الصف", "end": "شكراً لانتباهكم"},
    "fr": {"obj": "Qu’allons-nous apprendre ?", "hook": "Réfléchissons", "ans": "Réponse", "problem": "Énoncé", "task": "Consigne", "mat": "Matériel", "time": "Durée", "out": "Production", "exit": "Question de sortie",
           "sum": "À retenir", "min": "min", "why": "Pourquoi ?", "grade": "Classe", "end": "Merci de votre attention"},
    "en": {"obj": "What will we learn today?", "hook": "Think about it", "ans": "Answer", "problem": "Problem", "task": "Your task", "mat": "You need", "time": "Time", "out": "Result", "exit": "Exit question",
           "sum": "Key points", "min": "min", "why": "Why?", "grade": "Grade", "end": "Thank you"},
}
TYPES = ("question", "concept", "steps", "compare", "table", "chart", "timeline", "example", "quiz", "activity")


class DeckError(ValueError):
    pass


# ---------------- the data, cleaned ----------------
_SUP, _SUB = str.maketrans("0123456789+-n", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻ⁿ"), str.maketrans("0123456789", "₀₁₂₃₄₅₆₇₈₉")


def txt(v: Any, n: int = 400) -> str:
    """Plain text: no Markdown, no LaTeX left over, no control characters."""
    if isinstance(v, (list, tuple)):
        v = " ".join(txt(x, n) for x in v)
    elif isinstance(v, dict):
        v = v.get("text") or v.get("title") or ""
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(v if v is not None else ""))
    s = re.sub(r"\\[()\[\]]|\$\$?|\*\*|`|^#+\s*", "", s)
    s = re.sub(r"\\d?frac\{([^{}]*)\}\{([^{}]*)\}", lambda m: "/".join(x if re.fullmatch(r"[\w.]+", x) else f"({x})" for x in m.groups()), s)
    s = re.sub(r"\\sqrt\{([^{}]*)\}", r"√(\1)", s)
    for a, b in (("\\times", "×"), ("\\cdot", "·"), ("\\div", "÷"), ("\\pi", "π"), ("\\leq", "≤"), ("\\geq", "≥"), ("\\neq", "≠"), ("\\to", "→"), ("\\rightarrow", "→"), ("\\Delta", "Δ"), ("\\alpha", "α"), ("\\pm", "±"), ("\\degree", "°")):
        s = s.replace(a, b)
    s = re.sub(r"\\(?:text|mathrm|mathbf)\{([^{}]*)\}", r"\1", s)
    s = re.sub(r"\^\{([0-9n+\-]{1,4})\}|\^([0-9n])", lambda m: (m.group(1) or m.group(2)).translate(_SUP), s)
    s = re.sub(r"_\{([0-9]{1,3})\}|(?<=[A-Za-z)])_([0-9])", lambda m: (m.group(1) or m.group(2)).translate(_SUB), s)
    return re.sub(r"\s+", " ", s).strip()[:n]


def many(v: Any, k: int, n: int = 240) -> List[str]:
    return [x for x in (txt(i, n) for i in (v if isinstance(v, list) else [v] if v else [])[: k * 2]) if x][:k]


def clean(raw: Any, language: str = "ar") -> Dict[str, Any]:
    if not isinstance(raw, dict):
        raise DeckError("no deck")
    if not isinstance(raw.get("slides"), list):
        inner = next((v for v in raw.values() if isinstance(v, dict) and isinstance(v.get("slides"), list)), None)
        if inner is None:
            raise DeckError("no slides")
        raw = inner
    d = {"language": language if language in T else "ar", "title": txt(raw.get("title"), 120), "subtitle": txt(raw.get("subtitle"), 160), "cover_notes": txt(raw.get("notes"), 1500),
         "objectives": many(raw.get("objectives"), 5, 170), "objectives_notes": txt(raw.get("objectives_notes"), 1500), "summary": many(raw.get("summary"), 6, 200),
         "exit": txt(raw.get("exit_question"), 260), "summary_notes": txt(raw.get("summary_notes"), 1500), "slides": []}
    for s in raw["slides"][:26]:
        x = _slide(s) if isinstance(s, dict) else None
        if x:
            d["slides"].append(x)
    if not d["title"] or len(d["objectives"]) < 2 or len(d["summary"]) < 2:
        raise DeckError("title, objectives or summary missing")
    if len(d["slides"]) + 3 < MIN_SLIDES:
        raise DeckError(f"only {len(d['slides'])} complete slides")
    kinds = {s["type"] for s in d["slides"]}
    if not kinds & {"concept", "steps", "compare", "table", "timeline"} or "quiz" not in kinds:
        raise DeckError("no explanation or no question for the pupils")
    return d


def _slide(s: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    k, o = str(s.get("type") or ""), {"title": txt(s.get("title"), 110), "notes": txt(s.get("notes"), 1800), "image": txt(s.get("image"), 500)}
    if k not in TYPES or not o["title"]:
        return None
    o["type"] = k
    if k == "question":
        o.update(text=txt(s.get("text"), 320), hint=txt(s.get("hint"), 200))
        return o if o["text"] else None
    if k == "concept":
        o.update(text=txt(s.get("text"), 420), items=many(s.get("items"), 5, 170), figure=s.get("figure") if isinstance(s.get("figure"), dict) else None)
        return o if o["text"] or o["items"] else None
    if k == "steps":
        o["steps"] = [{"title": txt(x.get("title"), 60), "text": txt(x.get("text"), 190)} for x in s.get("steps") or [] if isinstance(x, dict) and txt(x.get("text") or x.get("title"))][:5]
        return o if len(o["steps"]) >= 2 else None
    if k == "compare":
        side = lambda v: {"title": txt((v or {}).get("title"), 60), "items": many((v or {}).get("items"), 5, 150)} if isinstance(v, dict) else {"title": "", "items": []}
        o.update(a=side(s.get("a")), b=side(s.get("b")))
        return o if o["a"]["items"] and o["b"]["items"] else None
    if k == "table":
        cols = many(s.get("columns"), 5, 60)
        rows = [[txt(c, 130) for c in r][: len(cols)] for r in s.get("rows") or [] if isinstance(r, list)][:7]
        o.update(columns=cols, rows=[r + [""] * (len(cols) - len(r)) for r in rows])
        return o if len(cols) >= 2 and len(rows) >= 2 else None
    if k == "chart":
        vals = []
        for v in s.get("values") or []:
            try:
                vals.append(float(v))
            except (TypeError, ValueError):
                return None
        cats = many(s.get("categories"), 10, 40)
        if not 2 <= len(cats) <= 10 or len(cats) != len(vals) or not all(map(math.isfinite, vals)):
            return None
        o.update(kind=s.get("kind") if s.get("kind") in ("bar", "line", "pie") else "bar", categories=cats, values=vals, unit=txt(s.get("unit"), 30), text=txt(s.get("text"), 300))
        return o
    if k == "timeline":
        o["events"] = [{"date": txt(x.get("date"), 30), "text": txt(x.get("text"), 130)} for x in s.get("events") or [] if isinstance(x, dict) and txt(x.get("text"))][:6]
        return o if len(o["events"]) >= 3 else None
    if k == "example":
        o.update(problem=txt(s.get("problem"), 420), steps=many(s.get("steps"), 6, 220), answer=txt(s.get("answer"), 220), figure=s.get("figure") if isinstance(s.get("figure"), dict) else None)
        return o if o["problem"] and o["steps"] and o["answer"] else None
    if k == "quiz":
        opts = many(s.get("options"), 4, 130)
        try:
            right = int(s.get("answer"))
        except (TypeError, ValueError):
            return None
        o.update(text=txt(s.get("text"), 320), options=opts, answer=right, why=txt(s.get("why"), 320))
        return o if o["text"] and len(opts) >= 2 and 0 <= right < len(opts) else None
    o.update(text=txt(s.get("text"), 460), materials=many(s.get("materials"), 5, 60), minutes=txt(s.get("minutes"), 12), result=txt(s.get("result"), 200))
    return o if o["text"] else None


# ---------------- drawing ----------------
class _Deck:
    def __init__(self, d: Dict[str, Any], meta: Dict[str, str], pictures: Dict[int, bytes]):
        self.d, self.meta, self.pictures, self.rtl, self.t = d, meta, pictures, d["language"] == "ar", T[d["language"]]
        self.p = Presentation()
        self.p.slide_width, self.p.slide_height = Inches(W), Inches(H)
        self.n = 0
        self.media = 0

    # x is counted from the reading side: the same layout serves both directions
    def X(self, x: float, w: float) -> float:
        return W - x - w if self.rtl else x

    def box(self, s, x, y, w, h, fill=None, line=None, shape=MSO_SHAPE.ROUNDED_RECTANGLE, radius=0.08):
        b = s.shapes.add_shape(shape, Inches(self.X(x, w)), Inches(y), Inches(w), Inches(h))
        if shape == MSO_SHAPE.ROUNDED_RECTANGLE:
            b.adjustments[0] = min(0.5, radius / max(min(w, h), 0.1))
        b.shadow.inherit = False
        if fill is None:
            b.fill.background()
        else:
            b.fill.solid(); b.fill.fore_color.rgb = C[fill]
        if line is None:
            b.line.fill.background()
        else:
            b.line.color.rgb = C[line]; b.line.width = Pt(1.25)
        return b

    def text(self, s, x, y, w, h, paras, size=20, color="ink", bold=False, align="start", anchor="top", low=13, gap=6, bullet=False):
        """Text that always fits its box: the size comes down before anything could overflow."""
        paras = [p if isinstance(p, tuple) else (p, {}) for p in (paras if isinstance(paras, list) else [paras])]
        while size > low and self.need([p for p, _ in paras], w - 0.15, size, gap, bullet) > h:
            size -= 1
        b = s.shapes.add_textbox(Inches(self.X(x, w)), Inches(y), Inches(w), Inches(h))
        f = b.text_frame
        f.word_wrap = True
        f.margin_left = f.margin_right = Inches(0.06); f.margin_top = f.margin_bottom = Inches(0.03)
        f.vertical_anchor = {"top": MSO_ANCHOR.TOP, "middle": MSO_ANCHOR.MIDDLE, "bottom": MSO_ANCHOR.BOTTOM}[anchor]
        for i, (t, o) in enumerate(paras):
            p = f.paragraphs[0] if i == 0 else f.add_paragraph()
            self.para(p, t, o.get("size", size), o.get("color", color), o.get("bold", bold), align, bullet)
            if i:
                p.space_before = Pt(gap)
        return b

    def para(self, p, t, size, color, bold, align="start", bullet=False):
        ar = self.rtl
        p.alignment = PP_ALIGN.CENTER if align == "center" else (PP_ALIGN.RIGHT if ar else PP_ALIGN.LEFT) if align == "start" else (PP_ALIGN.LEFT if ar else PP_ALIGN.RIGHT)
        pr = p._p.get_or_add_pPr()
        if ar:
            pr.set("rtl", "1")
        if bullet:
            ind = int(Pt(size * 1.05))
            pr.set("marL", str(ind)); pr.set("indent", str(-ind))
            c = pr.makeelement(qn("a:buClr"), {}); c.append(c.makeelement(qn("a:srgbClr"), {"val": "F2A93B"})); pr.append(c)
            pr.append(pr.makeelement(qn("a:buFont"), {"typeface": "Arial"}))
            pr.append(pr.makeelement(qn("a:buChar"), {"char": "●"}))
        r = p.add_run()
        r.text = t
        r.font.size, r.font.bold, r.font.color.rgb = Pt(size), bold, C[color]
        r.font.name = "Arial"
        rp = r._r.get_or_add_rPr()
        for tag in ("a:ea", "a:cs"):
            rp.append(rp.makeelement(qn(tag), {"typeface": "Arial"}))
        rp.set("lang", {"ar": "ar-LB", "fr": "fr-FR", "en": "en-US"}[self.d["language"]])

    @staticmethod
    def need(ps: List[str], w: float, size: float, gap: float, bullet: bool) -> float:
        w_pt, h = (w * 72) - (size * 1.2 if bullet else 0), 0.0
        for p in ps:
            ar = len(re.findall(r"[\u0600-\u06ff]", p)) > len(p) / 3
            per = size * (0.50 if ar else 0.54)
            lines, used = 1, 0.0
            for word in p.split(" "):
                wl = (len(word) + 1) * per
                if used + wl > w_pt and used:
                    lines, used = lines + 1, 0.0
                used += wl
                while used > w_pt:
                    lines, used = lines + 1, used - w_pt
            h += lines * size * 1.24 + gap
        return h / 72

    def slide(self, title: str = "", notes: str = "", dark: bool = False):
        s = self.p.slides.add_slide(self.p.slide_layouts[6])
        self.n += 1
        s.background.fill.solid(); s.background.fill.fore_color.rgb = C["navy" if dark else "white"]
        bar = self.box(s, 0, 0, W, 0.52, "blue" if dark else "navy", shape=MSO_SHAPE.RECTANGLE); bar.name = "header"
        self.text(s, 0.35, 0.06, 3, 0.4, BRAND, 17, "gold", True, anchor="middle").name = "brand"
        self.text(s, W - 8.35, 0.08, 8, 0.36, self.d["title"], 13, "white", align="end", anchor="middle", low=10)
        self.text(s, W - 1.1, 7.05, 0.8, 0.34, str(self.n), 12, "line" if dark else "grey", align="end", anchor="middle")
        if title:
            self.box(s, 0.45, 0.92, 0.12, 0.72, "gold", shape=MSO_SHAPE.RECTANGLE)
            self.text(s, 0.7, 0.82, W - 1.4, 0.92, title, 31, "white" if dark else "navy", True, anchor="middle", low=20)
        if notes:
            f = s.notes_slide.notes_text_frame
            f.text = notes
            if self.rtl:
                for p in f.paragraphs:
                    p._p.get_or_add_pPr().set("rtl", "1"); p.alignment = PP_ALIGN.RIGHT
        return s

    def picture(self, s, data: bytes, x, y, w, h, pad=0.0, frame="line", back="white") -> None:
        from PIL import Image
        iw, ih = Image.open(io.BytesIO(data)).size
        if frame:
            self.box(s, x, y, w, h, back, frame, radius=0.12)
        k = min((w - 2 * pad) / iw, (h - 2 * pad) / ih)
        pw, ph = iw * k, ih * k
        s.shapes.add_picture(io.BytesIO(data), Inches(self.X(x, w) + (w - pw) / 2), Inches(y + (h - ph) / 2), Inches(pw), Inches(ph))
        self.media += 1

    def side(self, s, o, x, y, w, h) -> bool:
        """The visual of a slide: its photo-like picture, or its checked scientific figure. False = none, the text takes the room."""
        if self.pictures.get(id(o)):
            self.picture(s, self.pictures[id(o)], x, y, w, h, 0.08)
            return True
        png, cap = figure_png(o.get("figure")) if o.get("figure") else (None, "")
        if not png:
            return False
        self.picture(s, png, x, y, w, h - (0.45 if cap else 0), 0.2, "line", "board" if o["figure"].get("kind") in ("molecule", "reaction") else "white")
        if cap:
            self.text(s, x, y + h - 0.4, w, 0.4, cap, 13, "grey", align="center", anchor="middle", low=10)
        return True

    # ---- the slides ----
    def build(self) -> bytes:
        self.cover(); self.objectives()
        for o in self.d["slides"]:
            getattr(self, o["type"])(o)
        self.summary()
        cp = self.p.core_properties
        cp.title, cp.author, cp.last_modified_by, cp.subject, cp.keywords, cp.comments = self.d["title"], BRAND, BRAND, self.meta.get("subject", "")[:200], "", ""
        out = io.BytesIO()
        self.p.save(out)
        return out.getvalue()

    def cover(self):
        s = self.slide("", self.d["cover_notes"], dark=True)
        pic = self.pictures.get(0)
        w = 7.0 if pic else 11.6
        self.box(s, 0.7, 2.05, 1.5, 0.09, "gold", shape=MSO_SHAPE.RECTANGLE)
        self.text(s, 0.7, 2.3, w, 2.1, self.d["title"], 46, "white", True, anchor="middle", low=26)
        if self.d["subtitle"]:
            self.text(s, 0.7, 4.45, w, 0.9, self.d["subtitle"], 21, "line", low=14)
        line = " · ".join(x for x in (self.meta.get("subject", ""), self.meta.get("grade", "")) if x)
        self.text(s, 0.7, 5.5, w, 0.5, line, 19, "gold", True, low=13)
        if pic:
            self.picture(s, pic, 8.05, 1.35, 4.75, 5.1, 0.08, "gold")
        else:
            for i, (x, y, r, c) in enumerate(((11.2, 1.0, 1.5, "blue"), (12.2, 2.3, 0.8, "gold"), (10.9, 2.6, 0.5, "green"))):
                self.box(s, x, y, r, r, c, shape=MSO_SHAPE.OVAL)

    def objectives(self):
        s, xs = self.slide(self.t["obj"], self.d["objectives_notes"]), self.d["objectives"]
        h = min(1.05, 4.95 / len(xs) - 0.14)
        for i, x in enumerate(xs):
            y = 2.0 + i * (h + 0.14)
            self.box(s, 0.7, y, 11.9, h, "sky")
            self.box(s, 0.85, y + (h - 0.62) / 2, 0.62, 0.62, "blue", shape=MSO_SHAPE.OVAL)
            self.text(s, 0.85, y + (h - 0.62) / 2, 0.62, 0.62, str(i + 1), 20, "white", True, "center", "middle")
            self.text(s, 1.7, y, 10.7, h, x, 25, anchor="middle")

    def question(self, o):
        s = self.slide(o["title"], o["notes"], dark=True)
        pic = self.pictures.get(id(o))
        w = 6.9 if pic else 11.7
        self.text(s, 0.8, 2.0, w, 3.2, o["text"], 33, "white", True, anchor="middle", low=19)
        if o["hint"]:
            self.box(s, 0.8, 5.5, w, 1.05, "blue")
            self.text(s, 1.0, 5.5, w - 0.4, 1.05, o["hint"], 19, "white", anchor="middle")
        if pic:
            self.picture(s, pic, 8.0, 2.0, 4.75, 4.55, 0.08, "gold")

    def concept(self, o):
        s = self.slide(o["title"], o["notes"])
        has = self.side(s, o, 7.55, 1.95, 5.1, 4.9)
        w, y = (6.6 if has else 11.95), 1.95
        if o["text"]:
            h = min(2.3, max(0.95, self.need([o["text"]], w - 0.5, 24, 0, False) + 0.3))
            self.box(s, 0.7, y, w, h, "cream")
            self.text(s, 0.9, y, w - 0.4, h, o["text"], 24, anchor="middle")
            y += h + 0.2
        if o["items"]:
            self.text(s, 0.7, y, w, 6.9 - y, o["items"], 26, gap=13, bullet=True)

    def steps(self, o):
        s, xs = self.slide(o["title"], o["notes"]), o["steps"]
        n = len(xs)
        w = (11.95 - 0.2 * (n - 1)) / n
        for i, x in enumerate(xs):
            at = 0.7 + i * (w + 0.2)
            self.box(s, at, 2.15, w, 4.4, "sky")
            head = self.box(s, at, 2.15, w, 0.95, "blue" if i % 2 == 0 else "green")
            self.text(s, at + 0.08, 2.15, w - 0.16, 0.95, f"{i + 1}. {x['title']}" if x["title"] else str(i + 1), 20, "white", True, "center", "middle", low=12)
            self.text(s, at + 0.12, 3.25, w - 0.24, 3.2, x["text"], 25, anchor="middle", align="center")

    def compare(self, o):
        s = self.slide(o["title"], o["notes"])
        for i, (side, c, bg) in enumerate(((o["a"], "blue", "sky"), (o["b"], "green", "mint"))):
            x = 0.7 + i * 6.1
            self.box(s, x, 2.0, 5.85, 4.8, bg)
            self.box(s, x, 2.0, 5.85, 0.85, c)
            self.text(s, x + 0.2, 2.0, 5.45, 0.85, side["title"], 23, "white", True, "center", "middle")
            self.text(s, x + 0.25, 3.05, 5.35, 3.6, side["items"], 25, gap=13, bullet=True)

    def table(self, o):
        s = self.slide(o["title"], o["notes"])
        cols, rows = o["columns"], o["rows"]
        hh = min(4.85 / (len(rows) + 1), 0.95)
        g = s.shapes.add_table(len(rows) + 1, len(cols), Inches(0.7), Inches(2.0), Inches(11.95), Inches(hh * (len(rows) + 1)))
        tb = g.table
        if self.rtl:
            tb._tbl.tblPr.set("rtl", "1")
        cw = 11.95 / len(cols)
        size = 22
        while size > 11 and sum(max(self.need([c], cw - 0.25, size, 0, False) for c in r) + 0.12 for r in [cols] + rows) > 4.85:
            size -= 1
        for i, r in enumerate([cols] + rows):
            tb.rows[i].height = Inches(hh)
            for j, v in enumerate(r):
                c = tb.cell(i, j)
                c.fill.solid(); c.fill.fore_color.rgb = C["navy" if i == 0 else "sky" if i % 2 == 0 else "white"]
                c.vertical_anchor = MSO_ANCHOR.MIDDLE
                c.margin_left = c.margin_right = Inches(0.1)
                self.para(c.text_frame.paragraphs[0], v, size, "white" if i == 0 else "ink", i == 0 or j == 0, "center" if i == 0 else "start")

    def chart(self, o):
        s = self.slide(o["title"], o["notes"])
        cd = CategoryChartData(); cd.categories = o["categories"]; cd.add_series(o["unit"] or o["title"], o["values"])
        kind = {"bar": XL_CHART_TYPE.COLUMN_CLUSTERED, "line": XL_CHART_TYPE.LINE_MARKERS, "pie": XL_CHART_TYPE.PIE}[o["kind"]]
        h = 3.95 if o["text"] else 4.9
        ch = s.shapes.add_chart(kind, Inches(0.9), Inches(1.95), Inches(11.5), Inches(h), cd).chart
        ch.font.size, ch.font.name = Pt(15), "Arial"
        ch.has_title = bool(o["unit"]) and o["kind"] != "pie"
        if ch.has_title:
            ch.chart_title.text_frame.text = o["unit"]; ch.chart_title.text_frame.paragraphs[0].runs[0].font.size = Pt(15)
        ch.has_legend = o["kind"] == "pie"
        pl = ch.plots[0]
        pl.has_data_labels = True; pl.data_labels.font.size = Pt(14); pl.data_labels.number_format, pl.data_labels.number_format_is_linked = "General", False
        if o["kind"] == "pie":
            ch.legend.position, ch.legend.include_in_layout = XL_LEGEND_POSITION.BOTTOM, False
        else:
            ch.value_axis.major_gridlines.format.line.color.rgb = C["line"]
            f = pl.series[0].format
            if o["kind"] == "bar":
                pl.gap_width = 70; f.fill.solid(); f.fill.fore_color.rgb = C["blue"]; pl.data_labels.position = XL_LABEL_POSITION.OUTSIDE_END
            else:
                f.line.color.rgb, f.line.width = C["blue"], Pt(3); pl.data_labels.position = XL_LABEL_POSITION.ABOVE
        if o["text"]:
            self.box(s, 0.7, 6.0, 11.95, 0.9, "cream")
            self.text(s, 0.9, 6.0, 11.55, 0.9, o["text"], 18, anchor="middle")

    def timeline(self, o):
        s, xs = self.slide(o["title"], o["notes"]), o["events"]
        w = 11.95 / len(xs)
        self.box(s, 0.7, 3.28, 11.95, 0.09, "gold", shape=MSO_SHAPE.RECTANGLE)
        for i, e in enumerate(xs):
            at = 0.7 + i * w
            self.box(s, at + w / 2 - 0.16, 3.16, 0.32, 0.32, "blue", "white", MSO_SHAPE.OVAL)
            self.text(s, at, 2.25, w, 0.8, e["date"], 20, "blue", True, "center", "bottom", low=12)
            self.box(s, at + 0.08, 3.75, w - 0.16, 2.9, "sky")
            self.text(s, at + 0.14, 3.85, w - 0.28, 2.7, e["text"], 23, align="center", anchor="middle", low=12)

    def example(self, o):
        s = self.slide(o["title"], o["notes"])
        has = self.side(s, o, 8.35, 3.45, 4.3, 3.45)
        h = min(1.6, max(0.9, self.need([o["problem"]], 11.4, 23, 0, False) + 0.3))
        self.box(s, 0.7, 1.9, 11.95, h, "cream", "gold")
        self.text(s, 0.95, 1.9, 11.45, h, o["problem"], 23, bold=True, anchor="middle")
        y, w = (max(1.9 + h + 0.15, 3.45) if has else 1.9 + h + 0.15), 7.45 if has else 11.95
        self.text(s, 0.7, y, w, 6.0 - y, [f"{i + 1}) {x}" for i, x in enumerate(o["steps"])], 25, gap=10, anchor="middle")
        self.box(s, 0.7, 6.08, w, 0.82, "mint", "green")
        self.text(s, 0.9, 6.08, w - 0.4, 0.82, f"{self.t['ans']}: {o['answer']}", 23, "green", True, anchor="middle")

    def quiz(self, o):
        """Two slides: the question first, then the same one with its answer (the pupils think before they see it)."""
        for show in (False, True):
            s = self.slide(o["title"], o["notes"] if show or not o["why"] else (o["notes"] + "\n" if o["notes"] else "") + f"{self.t['ans']}: {o['options'][o['answer']]}. {o['why']}")
            self.text(s, 0.7, 1.85, 11.95, 1.35, o["text"], 29, "navy", True, anchor="middle")
            two = len(o["options"]) > 2 and max(map(len, o["options"])) < 70
            hh = 1.0 if two else 0.78
            for i, x in enumerate(o["options"]):
                w = 5.88 if two else 11.95
                at, y = 0.7 + (i % 2) * 6.07 if two else 0.7, 3.4 + (i // 2 if two else i) * (hh + 0.15)
                good = show and i == o["answer"]
                self.box(s, at, y, w, hh, "green" if good else "sky", None if good else "line")
                self.text(s, at + 0.2, y, w - 0.4, hh, ("✓ " if good else "") + ("أبجد" if self.rtl else "ABCD")[i] + ") " + x, 24, "white" if good else "ink", good, anchor="middle")
            if show and o["why"]:
                y = 3.4 + (math.ceil(len(o["options"]) / 2) if two else len(o["options"])) * (hh + 0.15) + 0.05
                self.text(s, 0.7, y, 11.95, max(0.4, 6.95 - y), f"{self.t['why']} {o['why']}", 22, "green", anchor="top", low=12)

    def activity(self, o):
        s = self.slide(o["title"], o["notes"])
        chips = [(self.t["time"], f"{o['minutes']} {self.t['min']}" if re.fullmatch(r"[0-9\-–]+", o["minutes"]) else o["minutes"]), (self.t["mat"], "، ".join(o["materials"]) if self.rtl else ", ".join(o["materials"])), (self.t["out"], o["result"])]
        chips = [(a, b) for a, b in chips if b]
        has = bool(self.pictures.get(id(o)))
        if has:
            self.picture(s, self.pictures[id(o)], 8.35, 1.95, 4.3, 2.9, 0.08)
        self.box(s, 0.7, 1.95, 7.45 if has else 11.95, 2.9, "cream")
        self.text(s, 0.95, 1.95, 6.95 if has else 11.45, 2.9, o["text"], 27, anchor="middle")
        w = (11.95 - 0.2 * (len(chips) - 1)) / max(len(chips), 1)
        for i, (a, b) in enumerate(chips):
            at = 0.7 + i * (w + 0.2)
            self.box(s, at, 5.1, w, 1.75, ["sky", "mint", "cream"][i])
            self.text(s, at + 0.15, 5.15, w - 0.3, 0.5, a, 17, "blue", True, "center", "middle")
            self.text(s, at + 0.15, 5.65, w - 0.3, 1.15, b, 21, align="center", anchor="middle", low=11)

    def summary(self):
        s, d = self.slide(self.t["sum"], self.d["summary_notes"]), self.d
        h = 3.7 if d["exit"] else 4.9
        self.box(s, 0.7, 1.95, 11.95, h, "mint")
        self.text(s, 0.95, 2.05, 11.45, h - 0.2, d["summary"], 26, gap=12, bullet=True, anchor="middle")
        if d["exit"]:
            self.box(s, 0.7, 5.8, 11.95, 1.1, "navy")
            self.text(s, 0.95, 5.8, 11.45, 1.1, f"{self.t['exit']}: {d['exit']}", 20, "white", True, anchor="middle")


def figure_png(spec: Dict[str, Any]) -> Tuple[Optional[bytes], str]:
    """A figure spec → PNG on the board's green, or nothing when the figure does not pass its own checks."""
    f = figures.render(spec)
    if not f.get("ok"):
        return None, ""
    try:
        import fitz
        svg = f["svg"]
        if "<svg" not in svg[:300]:
            svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{f.get("vb")}">{svg}</svg>'
        page = fitz.open(stream=svg.encode(), filetype="svg")[0]
        k = 1400 / max(page.rect.width, page.rect.height, 1)
        return page.get_pixmap(matrix=fitz.Matrix(k, k), alpha=True).tobytes("png"), txt(f.get("caption"), 120)
    except Exception:
        return None, ""


def check(data: bytes) -> Dict[str, int]:
    """Opened again before anyone pays: a sound package, every slide with its NABIL AI header and something written on it."""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        if z.testzip() or "ppt/presentation.xml" not in z.namelist():
            raise DeckError("broken file")
        media = len([n for n in z.namelist() if n.startswith("ppt/media/")])
    p = Presentation(io.BytesIO(data))
    for i, s in enumerate(p.slides, 1):
        words = [x.text_frame.text for x in s.shapes if x.has_text_frame]
        if BRAND not in words or sum(len(w) for w in words) < 15:
            raise DeckError(f"slide {i} is empty or has no header")
        for x in s.shapes:
            if x.left < 0 or x.top < 0 or x.left + x.width > p.slide_width + 9525 or x.top + x.height > p.slide_height + 9525:
                raise DeckError(f"slide {i}: something is outside the slide")
    if len(p.slides) < MIN_SLIDES:
        raise DeckError("too few slides")
    return {"slides": len(p.slides), "media": media}


def picture_wishes(d: Dict[str, Any], most: int = 3) -> List[Tuple[int, str]]:
    """Which slides get a generated picture: the cover, then the first slides that asked for one and have no figure."""
    out = [(0, f"{d['title']}. {d['subtitle']}")]
    out += [(id(o), o["image"]) for o in d["slides"] if o["image"] and not o.get("figure") and o["type"] in ("question", "concept", "activity")]
    return out[:most]


def build(d: Dict[str, Any], meta: Dict[str, str], pictures: Optional[Dict[int, bytes]] = None) -> bytes:
    return _Deck(d, meta, pictures or {}).build()
