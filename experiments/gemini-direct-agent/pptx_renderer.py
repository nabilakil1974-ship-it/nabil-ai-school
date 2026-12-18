"""Deterministic server-side PPTX renderer. No shell, subprocess, Node, or external sandbox."""
from __future__ import annotations

import io
import re
import zipfile
from typing import Any

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import PP_ALIGN, MSO_ANCHOR, MSO_AUTO_SIZE
from pptx.util import Inches, Pt


NAVY = RGBColor(18, 37, 58)
TEAL = RGBColor(0, 151, 157)
GOLD = RGBColor(232, 166, 67)
INK = RGBColor(35, 49, 63)
MUTED = RGBColor(95, 111, 127)
PALE = RGBColor(239, 245, 248)
WHITE = RGBColor(255, 255, 255)
GREEN = RGBColor(54, 133, 104)
RED = RGBColor(184, 76, 76)


def _clean_text(value: Any, limit: int = 5000) -> str:
    if value is None:
        return ""
    if isinstance(value, (str, int, float)):
        return str(value).strip()[:limit]
    return ""


def validate_deck(data: Any) -> dict:
    if not isinstance(data, dict):
        raise ValueError("محتوى العرض ليس كائن JSON.")
    title = _clean_text(data.get("title"), 180)
    slides = data.get("slides")
    if not title or not isinstance(slides, list) or not 16 <= len(slides) <= 24:
        raise ValueError("يجب أن يتضمن العرض عنواناً ومن 16 إلى 24 شريحة مكتملة.")
    normalized = []
    seen_stages = set()
    visual_count = 0
    previous_stage = 0
    for index, raw in enumerate(slides, 1):
        if not isinstance(raw, dict):
            raise ValueError(f"الشريحة {index} ليست كائناً صالحاً.")
        slide_title = _clean_text(raw.get("title"), 180)
        stage = raw.get("stage")
        if not isinstance(stage, int) or isinstance(stage, bool) or stage < 1 or stage > 9:
            raise ValueError(f"رقم المرحلة التربوية في الشريحة {index} يجب أن يكون من 1 إلى 9.")
        if stage < previous_stage:
            raise ValueError(f"ترتيب المراحل غير صحيح عند الشريحة {index}؛ يجب ترتيب الشرائح تصاعدياً من المرحلة 1 إلى 9.")
        previous_stage = stage
        seen_stages.add(stage)
        if not slide_title:
            raise ValueError(f"عنوان الشريحة {index} مفقود.")
        body = _clean_text(raw.get("body"), 301)
        if len(body) > 300:
            raise ValueError(f"نص الشريحة {index} طويل؛ اختصره ليبقى واضحاً على الشاشة.")
        bullets = raw.get("bullets", [])
        if not isinstance(bullets, list) or len(bullets) > 4:
            raise ValueError(f"قائمة الشريحة {index} غير صالحة.")
        bullets = [_clean_text(x, 91) for x in bullets if _clean_text(x, 91)]
        if any(len(item) > 90 for item in bullets):
            raise ValueError(f"نقاط الشريحة {index} طويلة؛ اختصر كل نقطة.")
        visual = raw.get("visual") if isinstance(raw.get("visual"), dict) else {}
        kind = _clean_text(visual.get("type"), 30).lower()
        if kind not in {"steps", "timeline", "cycle", "compare", "equation", "table", "none"}:
            raise ValueError(f"نوع الرسم في الشريحة {index} غير مدعوم.")
        # Count only visuals that the renderer can actually draw; a type label
        # with empty fields must never satisfy the six-visual quality gate.
        if kind in {"steps", "timeline", "cycle"}:
            items = visual.get("items")
            if not isinstance(items, list):
                items = []
            items = [_clean_text(x, 91) for x in items[:5] if _clean_text(x, 91)]
            if any(len(x) > 90 for x in items):
                raise ValueError(f"عناصر الرسم في الشريحة {index} طويلة؛ اختصرها.")
            if len(items) < 2:
                if kind != "none":
                    raise ValueError(f"يحتاج رسم {kind} في الشريحة {index} إلى عنصرين واضحين على الأقل.")
            else:
                visual = {**visual, "items": items}
                visual_count += 1
        elif kind == "compare":
            left, right = _clean_text(visual.get("left"), 201), _clean_text(visual.get("right"), 201)
            if len(left) > 200 or len(right) > 200:
                raise ValueError(f"نص المقارنة في الشريحة {index} طويل؛ اختصره.")
            if not left or not right:
                raise ValueError(f"يحتاج رسم المقارنة في الشريحة {index} إلى طرفين واضحين.")
            visual = {**visual, "left": left, "right": right}
            visual_count += 1
        elif kind == "equation":
            equation = _clean_text(visual.get("text"), 141)
            if len(equation) > 140:
                raise ValueError(f"المعادلة في الشريحة {index} طويلة؛ قسّمها إلى خطوات.")
            if not equation:
                raise ValueError(f"المعادلة في الشريحة {index} فارغة.")
            visual = {**visual, "text": equation}
            visual_count += 1
        elif kind == "table":
            rows = visual.get("rows")
            if not isinstance(rows, list):
                rows = []
            clean_rows = []
            for row in rows[:4]:
                if isinstance(row, list):
                    cells = [_clean_text(v, 61) for v in row[:4]]
                    if any(len(cell) > 60 for cell in cells):
                        raise ValueError(f"نص إحدى خلايا الجدول في الشريحة {index} طويل.")
                    if len(cells) >= 2 and all(cells):
                        clean_rows.append(cells)
            if len(clean_rows) < 2:
                raise ValueError(f"يحتاج الجدول في الشريحة {index} إلى صفين وعمودين على الأقل.")
            if len({len(row) for row in clean_rows}) != 1:
                raise ValueError(f"عدد أعمدة الجدول في الشريحة {index} غير متطابق بين الصفوف.")
            visual = {**visual, "rows": clean_rows}
            visual_count += 1
        notes = _clean_text(raw.get("teacher_notes"), 5000)
        if len(notes) < 10:
            raise ValueError(f"ملاحظات الأستاذ في الشريحة {index} ناقصة.")
        normalized.append({
            "stage": stage,
            "title": slide_title,
            "section": _clean_text(raw.get("section"), 80),
            "body": body,
            "bullets": bullets,
            "visual": visual,
            "teacher_notes": notes,
        })
    if seen_stages != set(range(1, 10)):
        raise ValueError("العرض يجب أن يغطي المراحل التربوية التسع كلها، بالترتيب.")
    if visual_count < 6:
        raise ValueError("يجب أن تتضمن ست شرائح على الأقل رسماً أو مخططاً تعليمياً قابلاً للتحرير.")
    normalized.sort(key=lambda item: item["stage"])
    return {
        "title": title,
        "subject": _clean_text(data.get("subject"), 100),
        "grade": _clean_text(data.get("grade"), 80),
        "language": _clean_text(data.get("language"), 40) or "Arabic",
        "slides": normalized,
    }


def _set_rtl(paragraph, rtl: bool) -> None:
    if rtl:
        paragraph.alignment = PP_ALIGN.RIGHT
        try:
            paragraph._p.get_or_add_pPr().set("rtl", "1")
        except Exception:
            pass


def _textbox(slide, x, y, w, h, text, *, size=18, color=INK, bold=False,
             align=PP_ALIGN.LEFT, rtl=False, font="Aptos", margin=0.08):
    shape = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = shape.text_frame
    tf.clear()
    tf.word_wrap = True
    tf.auto_size = MSO_AUTO_SIZE.TEXT_TO_FIT_SHAPE
    tf.margin_left = Inches(margin)
    tf.margin_right = Inches(margin)
    tf.margin_top = Inches(margin)
    tf.margin_bottom = Inches(margin)
    p = tf.paragraphs[0]
    p.alignment = align
    _set_rtl(p, rtl)
    run = p.add_run()
    run.text = text
    run.font.name = font
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.color.rgb = color
    return shape


def _rounded_card(slide, x, y, w, h, fill=PALE, line=None):
    shape = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(x), Inches(y), Inches(w), Inches(h))
    shape.fill.solid()
    shape.fill.fore_color.rgb = fill
    shape.line.color.rgb = line or fill
    return shape


def _add_bullets(slide, items, x, y, w, h, rtl, font_size=19):
    if not items:
        return
    shape = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = shape.text_frame
    tf.clear()
    tf.word_wrap = True
    tf.auto_size = MSO_AUTO_SIZE.TEXT_TO_FIT_SHAPE
    tf.margin_left = Inches(0.16)
    tf.margin_right = Inches(0.16)
    tf.margin_top = Inches(0.12)
    for i, item in enumerate(items):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.text = ("•  " if not rtl else "•  ") + item
        p.level = 0
        p.space_after = Pt(12)
        p.alignment = PP_ALIGN.RIGHT if rtl else PP_ALIGN.LEFT
        _set_rtl(p, rtl)
        for r in p.runs:
            r.font.name = "Aptos"
            r.font.size = Pt(font_size)
            r.font.color.rgb = INK


def _visual(slide, visual: dict, rtl: bool):
    kind = _clean_text(visual.get("type"), 30).lower()
    if kind in ("steps", "timeline", "cycle"):
        items = visual.get("items", [])
        if not isinstance(items, list):
            return
        items = [_clean_text(x, 180) for x in items[:5] if _clean_text(x, 180)]
        if not items:
            return
        gap = 0.12
        total_w = 11.65
        box_w = (total_w - gap * (len(items)-1)) / len(items)
        y = 4.72
        for i, item in enumerate(items):
            x = 0.82 + i * (box_w + gap)
            _rounded_card(slide, x, y, box_w, 1.42, fill=PALE if i % 2 == 0 else RGBColor(226, 241, 241))
            _textbox(slide, x+0.08, y+0.18, box_w-0.16, 1.05, item, size=15,
                     color=NAVY, bold=True, align=PP_ALIGN.CENTER, rtl=rtl, margin=0.04)
            if i < len(items)-1:
                _textbox(slide, x+box_w-0.01, y+0.42, gap+0.03, 0.45, "←" if rtl else "→",
                         size=17, color=TEAL, bold=True, align=PP_ALIGN.CENTER)
    elif kind == "compare":
        left = _clean_text(visual.get("left"), 500)
        right = _clean_text(visual.get("right"), 500)
        _rounded_card(slide, 0.82, 4.55, 5.65, 1.72, fill=RGBColor(230, 242, 244))
        _rounded_card(slide, 6.82, 4.55, 5.65, 1.72, fill=RGBColor(250, 241, 224))
        _textbox(slide, 1.05, 4.75, 5.2, 1.3, left, size=17, color=NAVY, align=PP_ALIGN.CENTER, rtl=rtl)
        _textbox(slide, 7.05, 4.75, 5.2, 1.3, right, size=17, color=NAVY, align=PP_ALIGN.CENTER, rtl=rtl)
    elif kind == "equation":
        equation = _clean_text(visual.get("text"), 400)
        if equation:
            _rounded_card(slide, 1.25, 4.65, 10.95, 1.35, fill=RGBColor(231, 242, 243))
            _textbox(slide, 1.45, 4.83, 10.55, 0.95, equation, size=24, color=NAVY,
                     bold=True, align=PP_ALIGN.CENTER, rtl=rtl)
    elif kind == "table":
        rows = visual.get("rows", [])
        if not isinstance(rows, list) or not rows:
            return
        rows = rows[:4]
        x0, y0, total_w = 0.85, 4.35, 11.6
        row_h = min(0.45, 1.7 / max(1, len(rows)))
        for ri, row in enumerate(rows):
            if not isinstance(row, list):
                continue
            cells = [_clean_text(v, 90) for v in row[:4]]
            if not cells:
                continue
            cw = total_w / len(cells)
            for ci, cell in enumerate(cells):
                x = x0 + ci*cw
                fill = NAVY if ri == 0 else (PALE if ri % 2 else WHITE)
                _rounded_card(slide, x, y0+ri*row_h, cw-0.04, row_h-0.035, fill=fill)
                _textbox(slide, x+0.03, y0+ri*row_h+0.02, cw-0.1, row_h-0.07, cell,
                         size=12 if ri else 13, color=WHITE if ri == 0 else INK,
                         bold=(ri == 0), align=PP_ALIGN.CENTER, rtl=rtl, margin=0.02)



def _validate_pptx_package(raw: bytes, expected_slides: int, expected_header_meta: str) -> dict:
    """Inspect the actual OOXML package, not just the in-memory slide model."""
    import hashlib
    import xml.etree.ElementTree as ET

    if not isinstance(raw, (bytes, bytearray)) or len(raw) < 2048:
        raise RuntimeError("ملف PowerPoint فارغ أو غير مكتمل.")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            bad = zf.testzip()
            if bad:
                raise RuntimeError(f"ملف PPTX تالف داخل الحزمة: {bad}")
            names = set(zf.namelist())
            required = {
                "[Content_Types].xml", "_rels/.rels",
                "ppt/presentation.xml", "ppt/_rels/presentation.xml.rels",
            }
            missing = sorted(required - names)
            if missing:
                raise RuntimeError("أجزاء OOXML الأساسية مفقودة: " + ", ".join(missing))
            slide_names = sorted(
                (n for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                key=lambda n: int(re.search(r"slide(\d+)", n).group(1)),
            )
            note_names = sorted(
                (n for n in names if re.fullmatch(r"ppt/notesSlides/notesSlide\d+\.xml", n)),
                key=lambda n: int(re.search(r"notesSlide(\d+)", n).group(1)),
            )
            if len(slide_names) != expected_slides or not 16 <= len(slide_names) <= 24:
                raise RuntimeError("عدد الشرائح الفعلي داخل PPTX لا يطابق العدد المتوقع أو خارج النطاق التعليمي.")
            if len(note_names) != len(slide_names):
                raise RuntimeError("ملاحظات الأستاذ غير موجودة لكل شريحة.")
            ns = {
                "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
                "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
            }
            seen_content = set()
            total_shapes = 0
            for index, slide_name in enumerate(slide_names, 1):
                root = ET.fromstring(zf.read(slide_name))
                texts = [
                    (node.text or "").strip()
                    for node in root.findall(".//a:t", ns)
                    if (node.text or "").strip()
                ]
                if "NABIL AI" not in texts:
                    raise RuntimeError(f"ترويسة NABIL AI مفقودة من الشريحة {index}.")
                # Verify the visible brand and course metadata are present as
                # separate, readable header textboxes, inside the slide canvas.
                shape_texts = []
                header_shapes = {}
                for shape in root.findall(".//p:sp", ns):
                    paragraph_text = " ".join(
                        (node.text or "").strip()
                        for node in shape.findall(".//a:t", ns)
                        if (node.text or "").strip()
                    )
                    nv = shape.find("./p:nvSpPr/p:cNvPr", ns)
                    shape_name = nv.get("name", "") if nv is not None else ""
                    if paragraph_text:
                        shape_texts.append((shape_name, paragraph_text, shape))
                    if shape_name in {
                        "NABIL AI — Persistent Header",
                        "CRDP • Grade • Subject — Persistent Header",
                    }:
                        header_shapes[shape_name] = (paragraph_text, shape)
                for required_name, required_text in (
                    ("NABIL AI — Persistent Header", "NABIL AI"),
                    ("CRDP • Grade • Subject — Persistent Header", expected_header_meta),
                ):
                    found = header_shapes.get(required_name)
                    if not found or found[0] != required_text:
                        raise RuntimeError(f"ترويسة الهوية/المادة والصف مفقودة أو غير مطابقة في الشريحة {index}.")
                    shape = found[1]
                    xfrm = shape.find("./p:spPr/a:xfrm", ns)
                    off = xfrm.find("./a:off", ns) if xfrm is not None else None
                    ext = xfrm.find("./a:ext", ns) if xfrm is not None else None
                    if off is None or ext is None:
                        raise RuntimeError(f"موضع ترويسة الشريحة {index} غير قابل للتحقق.")
                    x, y = int(off.get("x", "-1")), int(off.get("y", "-1"))
                    w, h = int(ext.get("cx", "0")), int(ext.get("cy", "0"))
                    if x < 0 or y < 0 or w <= 0 or h <= 0 or x+w > 12191695 or y+h > 6858000:
                        raise RuntimeError(f"ترويسة الشريحة {index} خارج حدود الصفحة أو مقصوصة.")
                    run_sizes = [
                        int(node.get("sz", "0"))
                        for node in shape.findall(".//a:rPr", ns)
                        if node.get("sz") is not None
                    ]
                    if run_sizes and min(run_sizes) < 900:
                        raise RuntimeError(f"حجم خط الترويسة صغير وغير مقروء في الشريحة {index}.")
                meaningful = [t for t in texts if t != "NABIL AI" and not re.fullmatch(r"\d{1,3}", t)]
                if not meaningful:
                    raise RuntimeError(f"الشريحة {index} فارغة أو لا تحتوي محتوى تعليمياً.")
                normalized = " | ".join(meaningful)
                digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
                if digest in seen_content:
                    raise RuntimeError(f"اكتُشفت شريحة مكررة في المحتوى عند الشريحة {index}.")
                seen_content.add(digest)
                shape_count = len(root.findall(".//p:sp", ns)) + len(root.findall(".//p:pic", ns)) + len(root.findall(".//p:graphicFrame", ns))
                if shape_count < 4:
                    raise RuntimeError(f"الشريحة {index} لا تحتوي عناصر تصميم ومحتوى كافية.")
                total_shapes += shape_count
                notes_root = ET.fromstring(zf.read(note_names[index - 1]))
                note_text = " ".join(
                    (node.text or "").strip()
                    for node in notes_root.findall(".//a:t", ns)
                    if (node.text or "").strip()
                )
                if len(note_text) < 10:
                    raise RuntimeError(f"ملاحظات الأستاذ فارغة أو ناقصة في الشريحة {index}.")
            return {
                "slides": len(slide_names),
                "notes": len(note_names),
                "shapes": total_shapes,
                "media": sum(1 for n in names if n.startswith("ppt/media/") and not n.endswith("/")),
                "bytes": len(raw),
                "valid": True,
            }
    except zipfile.BadZipFile as exc:
        raise RuntimeError("الملف الناتج ليس حزمة PPTX سليمة.") from exc
    except ET.ParseError as exc:
        raise RuntimeError("تحتوي حزمة PowerPoint على XML غير صالح.") from exc


def render_pptx(deck: Any) -> tuple[bytes, int, int]:
    data = validate_deck(deck)
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank = prs.slide_layouts[6]
    rtl = any(ch in data["language"].lower() for ch in ("arab", "عرب"))
    for index, item in enumerate(data["slides"], 1):
        slide = prs.slides.add_slide(blank)
        bg = slide.background.fill
        bg.solid()
        bg.fore_color.rgb = WHITE

        # Persistent NABIL AI identity band.
        band = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, prs.slide_width, Inches(0.62))
        band.fill.solid()
        band.fill.fore_color.rgb = NAVY
        band.line.color.rgb = NAVY
        brand = _textbox(slide, 0.55, 0.12, 2.15, 0.34, "NABIL AI", size=17, color=WHITE, bold=True)
        brand.name = "NABIL AI — Persistent Header"
        # Repeat course identity on EVERY slide, not only the cover.
        header_meta = " • ".join(x for x in ("CRDP", data["grade"], data["subject"]) if x)
        meta_shape = _textbox(slide, 3.0, 0.13, 9.75, 0.32, header_meta, size=12,
                              color=RGBColor(210, 226, 235),
                              align=PP_ALIGN.RIGHT if rtl else PP_ALIGN.LEFT, rtl=rtl, margin=0.03)
        meta_shape.name = "CRDP • Grade • Subject — Persistent Header"

        _textbox(slide, 0.72, 0.9, 11.9, 0.75, item["title"], size=27, color=NAVY,
                 bold=True, align=PP_ALIGN.RIGHT if rtl else PP_ALIGN.LEFT, rtl=rtl)
        if index == 1:
            meta = "  •  ".join(x for x in (data["subject"], data["grade"], data["language"]) if x)
            _textbox(slide, 0.78, 1.63, 11.7, 0.42, meta, size=13, color=TEAL,
                     align=PP_ALIGN.RIGHT if rtl else PP_ALIGN.LEFT, rtl=rtl)

        body_y = 2.1 if index == 1 else 1.9
        if item["body"]:
            _rounded_card(slide, 0.82, body_y, 11.65, 1.0, fill=PALE)
            _textbox(slide, 1.02, body_y+0.12, 11.25, 0.76, item["body"], size=17,
                     color=INK, align=PP_ALIGN.RIGHT if rtl else PP_ALIGN.LEFT, rtl=rtl)
            bullet_y = body_y + 1.12
        else:
            bullet_y = body_y
        if item["bullets"]:
            _add_bullets(slide, item["bullets"], 0.95, bullet_y, 11.35, max(1.05, 4.35-bullet_y), rtl,
                         font_size=17 if len(item["bullets"]) > 4 else 19)
        _visual(slide, item["visual"], rtl)

        _textbox(slide, 11.75, 7.02, 0.9, 0.25, f"{index:02d}", size=10, color=MUTED,
                 align=PP_ALIGN.RIGHT)
        try:
            notes = slide.notes_slide.notes_text_frame
            notes.text = item["teacher_notes"]
        except Exception as exc:
            raise RuntimeError(f"تعذّر إدراج ملاحظات الأستاذ في الشريحة {index}: {exc}") from exc

    props = prs.core_properties
    props.title = data["title"]
    props.subject = data["subject"]
    props.author = "NABIL AI"
    props.keywords = "NABIL AI, educational presentation"
    stream = io.BytesIO()
    prs.save(stream)
    raw = stream.getvalue()
    import zipfile
    expected_header_meta = " • ".join(x for x in ("CRDP", data["grade"], data["subject"]) if x)
    report = _validate_pptx_package(raw, len(data["slides"]), expected_header_meta)
    return raw, report["slides"], report["media"]
