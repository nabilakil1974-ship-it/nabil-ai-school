"""Answer sheets that Nabil can read back from a scanner.

One coordinate system for printing and reading: an A4 page of 1240 × 1754 units (150 dpi). Every page has four black
corner squares (to straighten a crooked scan) and a QR code naming the exam, the student and the page. Page 1 holds the
student's name, class and number (printed for him), a 3-digit number grid for blank sheets (hundreds / tens / units, so 15
is 0-1-5 and can never be read as 150), and the A/B/C/D bubbles; then boxes for the written answers, sized by their marks.
Everything is drawn by code (SVG), so the reader knows exactly where each bubble and box is.
"""
from __future__ import annotations

import io
import re
from typing import Any, Dict, List, Optional

W, H = 1240, 1754
FID = 50                                   # corner square size
FIDS = [(40, 40), (W - 40 - FID, 40), (40, H - 40 - FID), (W - 40 - FID, H - 40 - FID)]
QR_BOX = (70, 110, 190)                    # x, y, size (top-left of the page, away from the Arabic header on the right)
R = 15                                     # bubble radius
ID_X0, ID_Y0, ID_DX, ID_DY = 330, 360, 64, 46
MCQ_Y0, MCQ_DY, MCQ_DX = 360, 46, 60
OPTS = "ABCD"
BOX_TOP_P1_MIN, BOX_BOTTOM = 0, H - 110
BOX_X0, BOX_X1 = 90, W - 90


def _esc(s: Any) -> str:
    return str(s if s is not None else "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def qr_svg(data: str, x: int, y: int, size: int) -> str:
    import qrcode
    q = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, border=2, box_size=1)
    q.add_data(data)
    q.make(fit=True)
    m = q.get_matrix()
    n = len(m)
    cell = size / n
    rects = "".join(f'<rect x="{x + c * cell:.2f}" y="{y + r * cell:.2f}" width="{cell + 0.05:.2f}" height="{cell + 0.05:.2f}"/>'
                    for r, row in enumerate(m) for c, v in enumerate(row) if v)
    return f'<rect x="{x}" y="{y}" width="{size}" height="{size}" fill="#fff"/><g fill="#000">{rects}</g>'


LINE_DY = 62                               # ruled lines of the free sheet


def layout(exam: Dict[str, Any], kind: str = "boxes", pages_n: int = 2) -> Dict[str, Any]:
    """Where every bubble and answer box is, page by page (the same for every student of this exam).
    kind "lined": ONE answer sheet for everybody, like the official exams — front: name, class, the number grid, the
    A/B/C/D bubbles, then ruled lines; back (and more pages if asked): ruled lines. The student writes «تمرين 1»,
    «تمرين 2»… above each answer; each page's ruled area is one region read as a whole."""
    mcq = [q for q in exam["questions"] if q["type"] == "mcq"]
    written = [q for q in exam["questions"] if q["type"] != "mcq"]
    cols = 1 if len(mcq) <= 12 else 2
    per_col = (len(mcq) + cols - 1) // cols if mcq else 0
    bubbles = []
    for i, q in enumerate(mcq):
        c, r = divmod(i, per_col) if per_col else (0, 0)
        x0 = 640 + c * 300
        y = MCQ_Y0 + r * MCQ_DY
        bubbles.append({"qid": q["id"], "label": q["label"], "y": y, "x": [x0 + 70 + k * MCQ_DX for k in range(len(q["options"]))]})
    id_grid = [[{"x": ID_X0 - c * ID_DX, "y": ID_Y0 + d * ID_DY, "digit": d} for d in range(10)] for c in range(3)]  # c=0 units (right)
    top1 = max(ID_Y0 + 10 * ID_DY, (MCQ_Y0 + per_col * MCQ_DY) if mcq else 0) + 40
    if kind == "lined":
        # compact top, more lines for the answers: the number as 3 short rows (hundreds / tens / units, 0-9 across),
        # the A/B/C/D bubbles in two columns beside it
        id_grid = [[{"x": 150 + d * 46, "y": 330 + (2 - c) * 44, "digit": d} for d in range(10)] for c in range(3)]
        rows = (len(mcq) + 1) // 2 if mcq else 0
        bubbles = []
        for i, q in enumerate(mcq):
            c, r = i // rows, i % rows
            x0 = 740 + c * 235
            bubbles.append({"qid": q["id"], "label": q["label"], "y": 330 + r * 44, "x": [x0 + 50 + k * 46 for k in range(len(q["options"]))]})
        top1 = max(330 + 3 * 44, 330 + rows * 44) + 20
        pages = []
        for n in range(1, max(2, min(4, pages_n)) + 1):
            y0 = top1 + 40 if n == 1 else 300
            pages.append({"page": n, "boxes": [{"qid": f"__free{n}", "label": "", "marks": 0, "x": BOX_X0, "y": y0,
                                                "w": BOX_X1 - BOX_X0, "h": BOX_BOTTOM - y0, "free": True}]})
        return {"w": W, "h": H, "mcq": bubbles, "id_grid": id_grid, "pages": pages, "kind": "lined"}
    pages: List[Dict[str, Any]] = [{"page": 1, "boxes": []}]
    y, page = top1, pages[0]
    for q in written:
        h = int(min(620, max(150, 70 + 55 * float(q["marks"]))))
        if y + h + 40 > BOX_BOTTOM:
            page = {"page": len(pages) + 1, "boxes": []}
            pages.append(page)
            y = 330
        page["boxes"].append({"qid": q["id"], "label": q["label"], "marks": q["marks"], "x": BOX_X0, "y": y + 34, "w": BOX_X1 - BOX_X0, "h": h})
        y += h + 50
    return {"w": W, "h": H, "mcq": bubbles, "id_grid": id_grid, "pages": pages}


SUBJ_EN = {"الرياضيات": "Mathematics", "الفيزياء": "Physics", "الكيمياء": "Chemistry", "علوم الحياة": "Biology", "العلوم": "Science",
           "اللغة العربية": "Arabic", "اللغة الفرنسية": "French", "اللغة الإنكليزية": "English", "التاريخ": "History",
           "الجغرافيا": "Geography", "التربية الوطنية": "Civics", "الاقتصاد": "Economics", "الاجتماع": "Sociology",
           "الفلسفة": "Philosophy", "المعلوماتية": "Computer science"}


def sheet_title(ex: Dict[str, Any]) -> str:
    """The answer sheet's heading, always in English (clear when printed and copied, whatever the exam's language)."""
    m = ex.get("meta") or {}
    subj = SUBJ_EN.get(str(m.get("subject") or ""), str(m.get("subject") or ""))
    if re.search("[\u0600-\u06ff]", subj):
        subj = ""
    klass = str(m.get("klass") or "")
    klass = "" if re.search("[\u0600-\u06ff]", klass) else klass
    return " — ".join(x for x in [f"Exam No. {ex['id']}", f"Grade {m.get('grade')}" + (f" ({klass})" if klass else ""), f"{subj} exam" if subj else ""] if x)


def _en_label(label: str) -> str:
    m = re.search(r"\d+", str(label))
    return f"Exercise {m.group(0)}" if re.search("[\u0600-\u06ff]", str(label)) and m else str(label)


def page_svg(exam: Dict[str, Any], lay: Dict[str, Any], student: Optional[Dict[str, Any]], page_no: int) -> str:
    key = student["key"] if student else "blank"
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="210mm" height="297mm" class="sheet">',
           f'<rect width="{W}" height="{H}" fill="#fff"/>']
    out += [f'<rect x="{x}" y="{y}" width="{FID}" height="{FID}" fill="#000"/>' for x, y in FIDS]
    qx, qy, qs = QR_BOX
    out.append(qr_svg(f"NB1|{exam['id']}|{key}|{page_no}", qx, qy, qs))
    t = 'font-family="Arial, Tahoma, sans-serif"'
    out.append(f'<text x="{W - 100}" y="140" {t} font-size="{30 if len(exam["title"]) < 34 else 24}" font-weight="700" text-anchor="end">{_esc(exam["title"])}</text>')
    out.append(f'<text x="{W - 100}" y="186" {t} font-size="24" text-anchor="end">Answer sheet — page {page_no} of {len(lay["pages"])}</text>')
    if student:
        out.append(f'<text x="{W - 100}" y="240" {t} font-size="30" font-weight="700" text-anchor="end">Name: {_esc(student["name"])}</text>')
        out.append(f'<text x="{W - 100}" y="286" {t} font-size="28" text-anchor="end">Class: {_esc(student.get("klass", ""))} — No.: {_esc(student.get("number", ""))}</text>')
    else:
        out.append(f'<text x="{W - 100}" y="240" {t} font-size="26" text-anchor="end">Name: ..........................  Class: ........  Section: ......  No.: ......</text>')
    if page_no == 1 and lay.get("kind") == "lined":
        out.append(f'<text x="640" y="306" {t} font-size="20" text-anchor="end">Your number: fill one circle in each row</text>')
        for c, name in enumerate(["units", "tens", "hundreds"]):
            row = lay["id_grid"][c]
            out.append(f'<text x="{row[-1]["x"] + 34}" y="{row[0]["y"] + 17}" {t} font-size="16" text-anchor="start">{name}</text>')
            for cell in row:
                out.append(f'<circle cx="{cell["x"]}" cy="{cell["y"] + 10}" r="{R}" fill="none" stroke="#000" stroke-width="2"/>'
                           f'<text x="{cell["x"]}" y="{cell["y"] + 17}" {t} font-size="16" text-anchor="middle" fill="#666">{cell["digit"]}</text>')
        if lay["mcq"]:
            out.append(f'<text x="{W - 90}" y="306" {t} font-size="20" text-anchor="end">Part 1: fill ONE circle with a pencil</text>')
        for b in lay["mcq"]:
            out.append(f'<text x="{b["x"][0] - 32}" y="{b["y"] + 17}" {t} font-size="20" font-weight="700" text-anchor="end">{_esc(b["label"])}</text>')
            for k, x in enumerate(b["x"]):
                out.append(f'<circle cx="{x}" cy="{b["y"] + 10}" r="{R}" fill="none" stroke="#000" stroke-width="2"/>'
                           f'<text x="{x}" y="{b["y"] + 17}" {t} font-size="16" text-anchor="middle" fill="#666">{OPTS[k]}</text>')
    elif page_no == 1:
        # the number grid (always printed; on a personal sheet the QR already says who the student is)
        out.append(f'<text x="{ID_X0 - ID_DX}" y="{ID_Y0 - 40}" {t} font-size="22" text-anchor="middle">Your number: one circle per column</text>')
        for c, name in enumerate(["units", "tens", "hundreds"]):
            out.append(f'<text x="{ID_X0 - c * ID_DX}" y="{ID_Y0 - 14}" {t} font-size="16" text-anchor="middle">{name}</text>')
            for cell in lay["id_grid"][c]:
                out.append(f'<circle cx="{cell["x"]}" cy="{cell["y"] + 10}" r="{R}" fill="none" stroke="#000" stroke-width="2"/>'
                           f'<text x="{cell["x"]}" y="{cell["y"] + 17}" {t} font-size="17" text-anchor="middle" fill="#666">{cell["digit"]}</text>')
        if lay["mcq"]:
            out.append(f'<text x="{lay["mcq"][0]["x"][0] + 60}" y="{MCQ_Y0 - 30}" {t} font-size="22" text-anchor="middle">Part 1: fill ONE circle with a pencil</text>')
        for b in lay["mcq"]:
            out.append(f'<text x="{b["x"][0] - 40}" y="{b["y"] + 17}" {t} font-size="22" font-weight="700" text-anchor="end">{_esc(b["label"])}</text>')
            for k, x in enumerate(b["x"]):
                out.append(f'<circle cx="{x}" cy="{b["y"] + 10}" r="{R}" fill="none" stroke="#000" stroke-width="2"/>'
                           f'<text x="{x}" y="{b["y"] + 17}" {t} font-size="17" text-anchor="middle" fill="#666">{OPTS[k]}</text>')
    for bx in lay["pages"][page_no - 1]["boxes"]:
        if bx.get("free"):                                  # ruled lines (light grey: the reader ignores them as ink)
            out.append(f'<text x="{bx["x"] + bx["w"]}" y="{bx["y"] - 12}" {t} font-size="21" font-weight="700" text-anchor="end">'
                       + ("Exercises — write “Exercise 1”, “Exercise 2”… above each answer" if page_no == 1 else f"Answers (continued) — page {page_no}") + '</text>')
            out.append(f'<rect x="{bx["x"]}" y="{bx["y"]}" width="{bx["w"]}" height="{bx["h"]}" fill="none" stroke="#999" stroke-width="2"/>')
            yy = bx["y"] + LINE_DY
            while yy < bx["y"] + bx["h"] - 10:
                out.append(f'<line x1="{bx["x"] + 10}" y1="{yy}" x2="{bx["x"] + bx["w"] - 10}" y2="{yy}" stroke="#cfcfcf" stroke-width="2"/>')
                yy += LINE_DY
            continue
        out.append(f'<text x="{bx["x"] + bx["w"]}" y="{bx["y"] - 10}" {t} font-size="22" font-weight="700" text-anchor="end">'
                   f'{_esc(_en_label(bx["label"]))} ({_g(bx["marks"])} marks)</text>')
        out.append(f'<rect x="{bx["x"]}" y="{bx["y"]}" width="{bx["w"]}" height="{bx["h"]}" fill="none" stroke="#000" stroke-width="2"/>')
    foot = ("Print front and back. Do not write on the black squares or the code." if lay.get("kind") == "lined"
            else "Write only inside the boxes. Do not write on the black squares or the code.")
    out.append(f'<text x="{W / 2}" y="{H - 70}" {t} font-size="16" text-anchor="middle" fill="#666">{foot}</text>')
    out.append("</svg>")
    return "".join(out)


def _g(x: Any) -> str:
    f = float(x)
    return str(int(f)) if f == int(f) else str(f)


def sheets_html(exam: Dict[str, Any], lay: Dict[str, Any], students: List[Dict[str, Any]], blanks: int = 0) -> str:
    """All answer sheets of a class, one A4 page each, ready to print (phone or computer)."""
    pages = []
    for st in list(students) + [None] * blanks:
        for p in range(1, len(lay["pages"]) + 1):
            pages.append(page_svg(exam, lay, st, p))
    return PRINT_HEAD.format(title=_esc(exam["title"]) + " — أوراق الإجابة") + "".join(f'<div class="pg">{s}</div>' for s in pages) + PRINT_TAIL


def sheets_pdf(exam: Dict[str, Any], lay: Dict[str, Any], students: List[Dict[str, Any]], blanks: int = 0) -> bytes:
    """The same answer sheets as one A4 PDF (drawn from the same page pictures, so the reading marks stay in place)."""
    import pymupdf
    out = pymupdf.open()
    for st in list(students) + [None] * blanks:
        for p in range(1, len(lay["pages"]) + 1):
            d = pymupdf.open(stream=page_svg(exam, lay, st, p).encode(), filetype="svg")
            out.insert_pdf(pymupdf.open("pdf", d.convert_to_pdf()))
    return out.tobytes(garbage=3, deflate=True)


PRINT_HEAD = """<!DOCTYPE html><html lang="ar" dir="rtl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title><style>
@page{{size:A4;margin:0}}body{{margin:0;background:#e9edf2;font-family:Arial,Tahoma,sans-serif}}
.bar{{position:sticky;top:0;background:#0d1b2a;color:#fff;padding:10px;display:flex;gap:10px;align-items:center;z-index:2}}
.bar button{{font:700 18px Arial;padding:10px 18px;border-radius:10px;border:0;background:#ffd966;cursor:pointer;min-height:44px}}
.pg{{width:210mm;height:297mm;margin:10px auto;background:#fff;box-shadow:0 2px 10px #0003;overflow:hidden}}.pg svg{{display:block;width:210mm;height:297mm}}
@media screen and (max-width:820px){{.pg{{width:96vw;height:calc(96vw*1.4143)}}.pg svg{{width:100%;height:100%}}}}
@media print{{.bar{{display:none}}body{{background:#fff}}.pg{{margin:0;box-shadow:none;page-break-after:always;break-after:page}}}}
</style></head><body><div class="bar"><button onclick="window.print()">🖨 اطبع</button><span>اطبع بحجم A4 وبلا تكبير أو تصغير (100%).</span></div>"""
PRINT_TAIL = "</body></html>"
