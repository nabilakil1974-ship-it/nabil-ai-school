"""Reading scanned answer sheets (free, on the server, no AI): straighten each page with its four corner squares, read
the QR (exam, student, page), the 3-digit number grid and the A/B/C/D bubbles, and cut out the written-answer boxes for
marking. Then draw the teacher's red pen on the page: ✓ / ✗, the mark of each part and the total.
"""
from __future__ import annotations

import io
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

import exam_sheets as S

RED = (30, 30, 220)  # BGR


def pages_from_upload(data: bytes, name: str = "") -> List[np.ndarray]:
    """Every page of a scanned PDF (or a photo) as a grayscale image."""
    import cv2
    if data[:5] == b"%PDF-" or name.lower().endswith(".pdf"):
        import pymupdf
        doc = pymupdf.open(stream=data, filetype="pdf")
        out = []
        for p in doc:
            zoom = max(1.0, min(3.0, 1754 / max(1.0, p.rect.height) * 1.3))
            pix = p.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), colorspace=pymupdf.csGRAY)
            out.append(np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width).copy())
        return out
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_GRAYSCALE)
    return [img] if img is not None else []


def find_corners(gray: np.ndarray) -> Optional[np.ndarray]:
    """Centres of the four black corner squares (top-left, top-right, bottom-left, bottom-right)."""
    import cv2
    h, w = gray.shape
    blur = cv2.GaussianBlur(gray, (5, 5), 0)
    _, bw = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    cnts, _ = cv2.findContours(bw, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    scale = w / S.W
    want = (S.FID * scale) ** 2
    cands = []
    for c in cnts:
        a = cv2.contourArea(c)
        if not (0.35 * want < a < 2.8 * want):
            continue
        x, y, cw, ch = cv2.boundingRect(c)
        if not (0.7 < cw / max(1, ch) < 1.4) or a / (cw * ch) < 0.8:
            continue
        m = cv2.moments(c)
        cands.append((m["m10"] / m["m00"], m["m01"] / m["m00"]))
    if len(cands) < 4:
        return None
    corners = []
    for tx, ty in ((0, 0), (w, 0), (0, h), (w, h)):
        best = min(cands, key=lambda p: (p[0] - tx) ** 2 + (p[1] - ty) ** 2)
        if (best[0] - tx) ** 2 + (best[1] - ty) ** 2 > (0.35 * max(w, h)) ** 2:
            return None
        corners.append(best)
    if len({(round(x), round(y)) for x, y in corners}) < 4:
        return None
    return np.array(corners, dtype=np.float32)


def straighten(gray: np.ndarray) -> Optional[np.ndarray]:
    import cv2
    pts = find_corners(gray)
    if pts is None:
        return None
    dst = np.array([(x + S.FID / 2, y + S.FID / 2) for x, y in S.FIDS], dtype=np.float32)
    M = cv2.getPerspectiveTransform(pts, dst)
    return cv2.warpPerspective(gray, M, (S.W, S.H), flags=cv2.INTER_LINEAR, borderValue=255)


def read_qr(page: np.ndarray) -> Optional[Dict[str, Any]]:
    import cv2
    x, y, s = S.QR_BOX
    det = cv2.QRCodeDetector()
    for crop in (page[max(0, y - 30):y + s + 30, max(0, x - 30):x + s + 30], page):
        big = cv2.resize(crop, None, fx=2, fy=2, interpolation=cv2.INTER_NEAREST) if crop.shape[0] < 400 else crop
        txt, _, _ = det.detectAndDecode(big)
        if txt and txt.startswith("NB1|"):
            parts = txt.split("|")
            if len(parts) == 4:
                try:
                    return {"exam": parts[1], "student": parts[2], "page": int(parts[3])}
                except ValueError:
                    return None
    return None


def _ink(page: np.ndarray, cx: float, cy: float, r: float = S.R * 0.72) -> float:
    """Share of dark pixels inside a bubble (its printed outline left out)."""
    y0, y1, x0, x1 = int(cy - r), int(cy + r) + 1, int(cx - r), int(cx + r) + 1
    patch = page[max(0, y0):y1, max(0, x0):x1]
    if patch.size == 0:
        return 0.0
    yy, xx = np.mgrid[max(0, y0):max(0, y0) + patch.shape[0], max(0, x0):max(0, x0) + patch.shape[1]]
    mask = (yy - cy) ** 2 + (xx - cx) ** 2 <= r * r
    return float((patch[mask] < 150).mean()) if mask.any() else 0.0


def choose(levels: List[float], filled: float = 0.42, gap: float = 0.18) -> Tuple[Optional[int], str]:
    """Which bubble is filled: one clear mark, none, or several (then it is not counted and the teacher sees it)."""
    order = sorted(range(len(levels)), key=lambda i: -levels[i])
    top = levels[order[0]]
    if top < filled:
        return None, "blank"
    if len(order) > 1 and levels[order[1]] >= filled and top - levels[order[1]] < gap:
        return None, "multiple"
    return order[0], "ok"


def _blank_box(crop) -> bool:
    """A box is empty when, after scanner specks are removed, it holds almost no ink. Counted in pixels, not as a share of
    the box: one line of writing in a big 12-mark box is still an answer."""
    import cv2
    if crop.size == 0:
        return True
    inner = crop[10:-10, 10:-10]
    if inner.size == 0:
        return True
    dark = (inner < 150).astype(np.uint8)
    dark = cv2.morphologyEx(dark, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    return int(dark.sum()) < 180


def read_page(page: np.ndarray, lay: Dict[str, Any], page_no: int) -> Dict[str, Any]:
    out: Dict[str, Any] = {"page": page_no}
    if page_no == 1:
        digits = []
        for col in lay["id_grid"]:
            k, st = choose([_ink(page, c["x"], c["y"] + 10) for c in col])
            digits.append(k if st == "ok" else None)
        out["number"] = None if any(d is None for d in digits) else digits[2] * 100 + digits[1] * 10 + digits[0]
        out["mcq"] = {}
        for b in lay["mcq"]:
            levels = [_ink(page, x, b["y"] + 10) for x in b["x"]]
            k, st = choose(levels)
            out["mcq"][b["qid"]] = {"choice": S.OPTS[k] if k is not None else None, "status": st}
    out["boxes"] = {}
    for bx in lay["pages"][page_no - 1]["boxes"]:
        crop = page[bx["y"]:bx["y"] + bx["h"], bx["x"]:bx["x"] + bx["w"]]
        out["boxes"][bx["qid"]] = {"crop": crop, "empty": _blank_box(crop)}
    return out


def png(img: np.ndarray) -> bytes:
    import cv2
    ok, buf = cv2.imencode(".png", img)
    return buf.tobytes() if ok else b""


def jpg(img: np.ndarray, q: int = 80) -> bytes:
    import cv2
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, q])
    return buf.tobytes() if ok else b""


def numbered(crop: np.ndarray, pad: int = 48) -> np.ndarray:
    """The ruled area with each writing line numbered in a white left margin (1 = the first line), so the marker can say
    exactly on which line each step is written."""
    import cv2
    out = cv2.copyMakeBorder(crop, 0, 0, pad, 0, cv2.BORDER_CONSTANT, value=255)
    k = 1
    while S.LINE_DY * k < crop.shape[0] - 5:
        cv2.putText(out, str(k), (4, S.LINE_DY * k - 18), cv2.FONT_HERSHEY_SIMPLEX, 0.7, 90, 2, cv2.LINE_AA)
        k += 1
    return out


# ---------------- the teacher's red pen ----------------
def _tick(img, x, y, s=26):
    import cv2
    cv2.polylines(img, [np.array([(x - s, y), (x - s // 3, y + s * 2 // 3), (x + s, y - s)], np.int32)], False, RED, 5, cv2.LINE_AA)


def _cross(img, x, y, s=20):
    import cv2
    cv2.line(img, (x - s, y - s), (x + s, y + s), RED, 5, cv2.LINE_AA)
    cv2.line(img, (x + s, y - s), (x - s, y + s), RED, 5, cv2.LINE_AA)


def _text(img, txt, x, y, size=1.1, thick=3):
    import cv2
    cv2.putText(img, txt, (int(x), int(y)), cv2.FONT_HERSHEY_SIMPLEX, size, RED, thick, cv2.LINE_AA)


def fmt(m: float) -> str:
    return "%g" % (round(float(m) * 4) / 4)


def red_pen(page: np.ndarray, lay: Dict[str, Any], page_no: int, result: Dict[str, Any], total: Optional[Tuple[float, float]]) -> np.ndarray:
    """The scanned page with ✓ / ✗, the marks of each answer and (page 1) the total, in red."""
    import cv2
    img = cv2.cvtColor(page, cv2.COLOR_GRAY2BGR)
    if page_no == 1:
        for b in lay["mcq"]:
            r = result["mcq"].get(b["qid"])
            if not r:
                continue
            x = b["x"][-1] + (34 if lay.get("kind") == "lined" else 55)
            lined = lay.get("kind") == "lined"
            if r["correct"]:
                _tick(img, x, b["y"] + 12, 16 if lined else 26)
            else:
                _cross(img, x, b["y"] + 10, 13 if lined else 20)
                k = S.OPTS.index(r["key"]) if r["key"] in S.OPTS else None
                if k is not None and k < len(b["x"]):
                    cv2.circle(img, (int(b["x"][k]), int(b["y"] + 10)), S.R + 7, RED, 3, cv2.LINE_AA)
            m = r.get("mark") or 0                           # the mark of each multiple-choice question, by its tick
            lbl = ("+" + fmt(m)) if m else "0"
            if lined:
                _text(img, lbl, x - 14, b["y"] + 40, 0.55, 2)
            else:
                _text(img, lbl, x + 30, b["y"] + 22, 0.8, 2)
        check = [f"Ex{i}" for i, r in enumerate(result.get("written", {}).values(), 1) if r.get("review")]
        check += [f"Q{k[1:]} (2 circles)" for k, r in result.get("mcq", {}).items() if r.get("status") == "multiple"]
        if result.get("missing_pages"):
            check.append("page " + ", ".join(str(p) for p in result["missing_pages"]) + " missing")
        if check:                                            # a note for the teacher at the very top
            _text(img, "TEACHER, PLEASE CHECK: " + "; ".join(check)[:70], 115, 82, 0.8, 2)
        if total:
            cv2.rectangle(img, (285, 110), (465, 230), RED, 4, cv2.LINE_AA)
            _text(img, fmt(total[0]), 300, 175, 1.6, 4)
            _text(img, "/ " + fmt(total[1]), 360, 215, 1.0, 3)
    if lay.get("kind") == "lined" and page_no == 1:
        # one free sheet: the marks of every exercise in one red line under the total (clear of the code)
        mq = result.get("mcq") or {}
        part1 = (f"Part1 {fmt(sum((v.get('mark') or 0) for v in mq.values()))}/{fmt(sum((v.get('out_of') or 0) for v in mq.values()))}   "
                 if mq and all("out_of" in v for v in mq.values()) else "")
        line = part1 + "   ".join(f"Ex{i} " + (fmt(r["mark"]) + "?" if r.get("review") and r.get("mark") is not None else "?" if r.get("mark") is None else fmt(r["mark"]))
                          + "/" + fmt(float(r.get("out_of") or 0)) for i, (qid, r) in enumerate(result["written"].items(), 1))
        _text(img, line, 285, 266, 0.75, 2)
    for bx in lay["pages"][page_no - 1]["boxes"]:
        if not bx.get("free"):
            continue
        items = [(int(bx["y"] + a["y"] * bx["h"]), a) for r in result["written"].values()
                 for a in (r.get("at") or []) if a.get("box") == bx["qid"]]
        items.sort(key=lambda t: t[0])
        lines: List[List[Any]] = []                          # steps written on the same line are marked side by side
        for y, a in items:
            if lines and abs(y - lines[-1][0]) < 34:
                lines[-1][1].append(a)
            else:
                lines.append([y, [a]])
        for y, group in lines:
            x = bx["x"] + bx["w"] - 115
            notes = []
            for a in reversed(group):
                if a["verdict"] == "unclear":
                    _text(img, "? teacher", x - 40, y + 8, 0.7, 2)
                    x -= 150
                    continue
                if a["verdict"] in ("ok", "partial"):
                    _tick(img, x, y, 16)
                else:
                    _cross(img, x, y, 13)
                _text(img, ("+" + fmt(a["got"])) if a["verdict"] == "ok" else fmt(a["got"]) + "/" + fmt(a["of"]), x + 22, y + 8, 0.7, 2)
                if a.get("note"):
                    notes.append(a["note"])
                x -= 125
            if notes:
                t = "; ".join(notes)[:60]
                _text(img, t, max(bx["x"] + 20, bx["x"] + bx["w"] - 40 - 12 * len(t)), y + 34, 0.6, 2)
    for bx in lay["pages"][page_no - 1]["boxes"]:
        if bx.get("free"):
            continue
        r = result["written"].get(bx["qid"])
        if not r:
            continue
        x, y = bx["x"] + 16, bx["y"] - 16
        mark = r.get("mark")
        if r.get("review"):
            _text(img, "?", x, y, 1.4, 4)
        elif mark is not None and mark >= float(bx["marks"]) - 1e-9:
            _tick(img, x + 20, y - 12)
        elif mark is not None and mark <= 1e-9:
            _cross(img, x + 20, y - 12)
        cv2.rectangle(img, (bx["x"] + 70, bx["y"] - 48), (bx["x"] + 220, bx["y"] - 4), RED, 3, cv2.LINE_AA)
        _text(img, (fmt(mark) if mark is not None else "..") + "/" + fmt(float(bx["marks"])), bx["x"] + 80, bx["y"] - 14, 0.95, 3)
    return img


def pdf_from_images(images: List[np.ndarray]) -> bytes:
    import pymupdf
    doc = pymupdf.open()
    for im in images:
        b = jpg(im, 82)
        page = doc.new_page(width=595, height=842)
        page.insert_image(page.rect, stream=b)
    return doc.tobytes(deflate=True)
