"""The fast road of «📁 شغلك جاهز» (Ustaz Nabil 25/12: «8 دقايق كتير، بدّو ثواني»).

One OpenRouter answer describes the file as JSON; the file itself is drawn here with openpyxl / python-docx in a second.
The hosted shell (jobs.py) stays only for what this road cannot do (PowerPoint, PDF, editing a file's own layout)."""
from __future__ import annotations

import io
import re
from typing import Any, Dict, List, Tuple

AR = re.compile(r"[\u0600-\u06FF]")

SPEC = """أنت تنفّذ طلب ملف لمستخدم منصة NABIL AI. أجب بكائن JSON واحد فقط، بلا أي نص خارجه، بهذا الشكل:
{"kind":"xlsx" أو "docx","file":"اسم قصير للملف بلا لاحقة","note":"جملة قصيرة بلغة الطلب عما فعلت",
 "sheets":[{"name":"اسم الورقة","rows":[["عنوان1","عنوان2"],["قيمة",12]],"widths":[18,12]}],
 "blocks":[{"t":"h1","x":"عنوان"},{"t":"h2","x":"..."},{"t":"p","x":"فقرة"},{"t":"ul","items":["..."]},{"t":"table","rows":[["..",".."]]}]}
قواعد:
- Excel ("xlsx") للجداول والعلامات والحسابات والقوائم؛ Word ("docx") للنصوص والأبحاث والاستبيانات والرسائل. اتبع ما طلبه المستخدم إن سمّى النوع.
- في Excel: الصف الأول عناوين. الأرقام أرقام لا نص. للحسابات استعمل صيغ Excel حقيقية تبدأ بـ = مثل "=SUM(B2:D2)" و "=AVERAGE(B2:D2)" و "=ROUND(E2/3,2)"؛ أرقام الصفوف تبدأ من 2 بعد العناوين.
- إن أعطيت محتوى ملف، فاعمل عليه هو بالضبط ولا تحذف منه شيئاً لم يُطلب حذفه.
- لا تختلق أسماء حقيقية أو مراجع أو أرقاماً رسمية؛ للأمثلة استعمل أسماء عامة واضحة أنها أمثلة.
- لغة واحدة، لغة الطلب.
- إن كان الطلب غير واضح فأجب {"question":"سؤال قصير واحد"}."""


def text_of(data: bytes, name: str, mime: str) -> str:
    """What a sent file says, so the model can work on it (tables kept as rows)."""
    n = (name or "").lower()
    try:
        if n.endswith(".xlsx") or "spreadsheet" in (mime or ""):
            import openpyxl
            wb = openpyxl.load_workbook(io.BytesIO(data), data_only=False)
            out = []
            for ws in wb.worksheets[:5]:
                out.append(f"# ورقة: {ws.title}")
                for r in ws.iter_rows(values_only=True, max_row=400):
                    if any(v is not None for v in r):
                        out.append(" | ".join("" if v is None else str(v) for v in r))
            return "\n".join(out)[:30000]
        if n.endswith(".docx") or "wordprocessing" in (mime or ""):
            import docx
            d = docx.Document(io.BytesIO(data))
            out = [p.text for p in d.paragraphs if p.text.strip()]
            for t in d.tables:
                out += [" | ".join(c.text for c in r.cells) for r in t.rows]
            return "\n".join(out)[:30000]
        if n.endswith(".pdf") or mime == "application/pdf":
            import fitz
            return "\n".join(p.get_text() for p in fitz.open(stream=data, filetype="pdf"))[:30000]
        if n.endswith((".csv", ".txt")) or (mime or "").startswith("text/"):
            return data.decode("utf-8", "replace")[:30000]
    except Exception:
        return ""
    return ""


def fits(text: str, name: str, mime: str) -> bool:
    """This road fits unless the person wants PowerPoint / PDF or the file is a picture or a presentation."""
    if (mime or "").startswith("image/") or (name or "").lower().endswith((".ppt", ".pptx")):
        return False
    return not re.search(r"(powerpoint|بوربوينت|باوربوينت|شرائح|\bpptx?\b|\bpdf\b|بي دي اف)", text or "", re.I)


def _num(v: Any) -> Any:
    if isinstance(v, str):
        s = v.strip().replace(",", "")
        if re.fullmatch(r"-?\d+(\.\d+)?", s):
            return float(s) if "." in s else int(s)
    return v


def xlsx(spec: Dict[str, Any]) -> bytes:
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    rtl = bool(AR.search(str(spec)))
    for sh in (spec.get("sheets") or [])[:10]:
        ws = wb.create_sheet(str(sh.get("name") or "Sheet")[:31] or "Sheet")
        ws.sheet_view.rightToLeft = rtl
        rows = sh.get("rows") or []
        for i, r in enumerate(rows[:2000], 1):
            for j, v in enumerate((r or [])[:60], 1):
                c = ws.cell(row=i, column=j, value=_num(v))
                c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
                if i == 1:
                    c.font = Font(bold=True, color="FFFFFF")
                    c.fill = PatternFill("solid", fgColor="1F4E79")
        n = max((len(r or []) for r in rows), default=0)
        widths = sh.get("widths") or []
        for j in range(1, n + 1):
            w = widths[j - 1] if j - 1 < len(widths) and isinstance(widths[j - 1], (int, float)) else max(
                [len(str((r or [None] * n)[j - 1] if j - 1 < len(r or []) else "")) for r in rows[:200]] + [8]) + 2
            ws.column_dimensions[get_column_letter(j)].width = min(max(w, 8), 50)
        ws.freeze_panes = "A2"
    if not wb.worksheets:
        raise ValueError("ما في ورقة بالجواب")
    b = io.BytesIO(); wb.save(b); return b.getvalue()


def docx_file(spec: Dict[str, Any]) -> bytes:
    import docx
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement
    d = docx.Document()
    rtl = bool(AR.search(str(spec)))

    def bidi(p):
        if rtl:
            pPr = p._p.get_or_add_pPr(); e = OxmlElement("w:bidi"); e.set(qn("w:val"), "1"); pPr.append(e)
            p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
            for r in p.runs:
                r.font.rtl = True
        return p
    for b in (spec.get("blocks") or [])[:600]:
        t = b.get("t")
        if t in ("h1", "h2", "h3"):
            bidi(d.add_heading(str(b.get("x") or ""), level={"h1": 1, "h2": 2, "h3": 3}[t]))
        elif t == "ul":
            for it in (b.get("items") or [])[:100]:
                bidi(d.add_paragraph(str(it), style="List Bullet"))
        elif t == "table":
            rows = [r for r in (b.get("rows") or []) if isinstance(r, list)][:300]
            if rows:
                n = max(len(r) for r in rows)
                tb = d.add_table(rows=len(rows), cols=n); tb.style = "Table Grid"
                for i, r in enumerate(rows):
                    for j in range(n):
                        cell = tb.cell(i, j); cell.text = str(r[j]) if j < len(r) else ""
                        for p in cell.paragraphs:
                            bidi(p)
                            if i == 0:
                                for run in p.runs:
                                    run.bold = True
        else:
            bidi(d.add_paragraph(str(b.get("x") or "")))
    b = io.BytesIO(); d.save(b); return b.getvalue()


def build(spec: Dict[str, Any]) -> Tuple[bytes, str]:
    kind = "xlsx" if spec.get("kind") == "xlsx" or (spec.get("sheets") and not spec.get("blocks")) else "docx"
    name = re.sub(r"[^\w\- ]+", "", str(spec.get("file") or "NABIL_AI"), flags=re.U).strip().replace(" ", "_")[:60] or "NABIL_AI"
    return (xlsx(spec) if kind == "xlsx" else docx_file(spec)), f"{name}.{kind}"
