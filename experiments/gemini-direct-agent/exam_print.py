"""Printable pages of an exam: the question paper (official-exam layout) and the marking scheme (أسس التصحيح)."""
from __future__ import annotations

from typing import Any, Dict

import exam_omr as O
import exam_sheets as S

E = S._esc

KATEX = ('<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.css">'
         '<script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.js"></script>'
         '<script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/contrib/auto-render.min.js" '
         'onload="renderMathInElement(document.body,{delimiters:[{left:\'\\\\(\',right:\'\\\\)\',display:false},{left:\'\\\\[\',right:\'\\\\]\',display:true}]})"></script>')

STYLE = """@page{size:A4;margin:14mm}body{margin:0;background:#e9edf2;font:16px/1.7 Arial,Tahoma,sans-serif;color:#111}
.bar{position:sticky;top:0;background:#0d1b2a;color:#fff;padding:10px;display:flex;gap:10px;align-items:center;z-index:2}
.bar button{font:700 18px Arial;padding:10px 18px;border-radius:10px;border:0;background:#ffd966;cursor:pointer;min-height:44px}
.paper{max-width:190mm;margin:12px auto;background:#fff;padding:12mm;box-shadow:0 2px 10px #0003}
.head{display:grid;grid-template-columns:1fr auto 1fr;gap:8px;align-items:center;border:2px solid #111;padding:8px 12px;margin-bottom:12px}
.head .c{text-align:center;font-weight:700;font-size:18px}.head .l{text-align:left}
h2{font-size:17px;border-bottom:2px solid #111;padding-bottom:4px;margin:18px 0 8px}
.q{margin:8px 0;break-inside:avoid}.opts{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:2px 18px;margin:4px 18px}
.mk{float:left;font-weight:700}.ltr{direction:ltr;text-align:left}
table{border-collapse:collapse;width:100%;margin:6px 0}td,th{border:1px solid #333;padding:5px 8px;vertical-align:top}th{background:#eef2f7}
@media screen and (max-width:700px){.paper{padding:5mm;margin:0}.opts{grid-template-columns:1fr}}
@media print{.bar{display:none}body{background:#fff}.paper{box-shadow:none;margin:0;padding:0;max-width:none}}"""


def _dir(exam_meta: Dict[str, Any]) -> str:
    return "ltr" if exam_meta.get("language") in ("en", "fr") else "rtl"


def _shell(title: str, body: str, d: str) -> str:
    return (f'<!DOCTYPE html><html lang="{"ar" if d == "rtl" else "en"}" dir="{d}"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1"><title>{E(title)}</title><style>{STYLE}</style>{KATEX}</head>'
            f'<body><div class="bar" dir="rtl"><button onclick="window.print()">🖨 اطبع</button><span>{E(title)}</span></div>{body}</body></html>')


def _head(ex: Dict[str, Any], what: str) -> str:
    m = ex["meta"]
    return (f'<div class="head"><div>المدرسة: ..................<br>الصف: {E(m.get("grade"))} {E(m.get("klass") or "")}</div>'
            f'<div class="c">{E(what)}<br>{E(m.get("subject"))} — مسابقة رقم {ex["id"]}</div>'
            f'<div class="l">المدّة: {E(m.get("duration"))} دقيقة<br>العلامة: {O.fmt(m.get("total", 20))}</div></div>')


def paper_html(ex: Dict[str, Any]) -> str:
    exam, d = ex["exam"], _dir(ex["meta"])
    mcq = [q for q in exam["questions"] if q["type"] == "mcq"]
    wr = [q for q in exam["questions"] if q["type"] != "mcq"]
    body = [f'<div class="paper">{_head(ex, "مسابقة")}']
    if exam.get("instructions"):
        body.append("<p>" + "<br>".join(E(x) for x in exam["instructions"]) + "</p>")
    body.append("<p><b>أجب على ورقة الإجابة: عبّي دائرة واحدة لكل سؤال من القسم الأول، واكتب حلّ التمارين بالمربعات.</b></p>")
    if mcq:
        body.append(f'<h2>القسم الأول: اختر الإجابة الصحيحة ({O.fmt(sum(q["marks"] for q in mcq))} علامات)</h2>')
        for q in mcq:
            body.append(f'<div class="q"><span class="mk">({O.fmt(q["marks"])})</span><b>{E(q["label"])}.</b> {E(q["stem"])}'
                        f'<div class="opts">' + "".join(f"<div><b>{S.OPTS[k]}.</b> {E(o)}</div>" for k, o in enumerate(q["options"])) + "</div></div>")
    for q in wr:
        body.append(f'<h2>{E(q["label"])} <span class="mk">({O.fmt(q["marks"])} علامات)</span></h2><div class="q">{E(q["stem"]).replace(chr(10), "<br>")}')
        for p in q.get("parts") or []:
            body.append(f'<div><b>{E(p["label"])})</b> {E(p["text"])}</div>')
        body.append("</div>")
    body.append("<p style='text-align:center;margin-top:20px'>— انتهت الأسئلة — بالتوفيق —</p></div>")
    return _shell(ex["title"] + " — الأسئلة", "".join(body), d)


def scheme_html(ex: Dict[str, Any]) -> str:
    exam, d = ex["exam"], _dir(ex["meta"])
    body = [f'<div class="paper">{_head(ex, "أسس التصحيح")}']
    mcq = [q for q in exam["questions"] if q["type"] == "mcq"]
    if mcq:
        body.append("<h2>القسم الأول</h2><table><tr><th>السؤال</th>" + "".join(f"<th>{E(q['label'])}</th>" for q in mcq) + "</tr>"
                    "<tr><td>الجواب</td>" + "".join(f"<td><b>{q['key']}</b></td>" for q in mcq) + "</tr>"
                    "<tr><td>العلامة</td>" + "".join(f"<td>{O.fmt(q['marks'])}</td>" for q in mcq) + "</tr></table>")
    for q in exam["questions"]:
        if q["type"] == "mcq":
            continue
        body.append(f'<h2>{E(q["label"])} ({O.fmt(q["marks"])} علامات)</h2>')
        if q.get("answer"):
            body.append(f'<p><b>الحل:</b><br>{E(q["answer"]).replace(chr(10), "<br>")}</p>')
        body.append("<table><tr><th>ما يُعطى عليه العلامة</th><th>العلامة</th></tr>" +
                    "".join(f"<tr><td>{E(p['point'])}</td><td>{O.fmt(p['marks'])}</td></tr>" for p in q["scheme"]) + "</table>")
    body.append("</div>")
    return _shell(ex["title"] + " — أسس التصحيح", "".join(body), d)
