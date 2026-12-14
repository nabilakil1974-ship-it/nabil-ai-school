"""Sheets are printed and read back: a filled sheet is scanned crooked, smaller, with noise, as a PDF; Nabil finds the
student (QR), his number (0-1-5, never 150), the A/B/C/D answers (blank and double marks caught) and the written boxes."""
import unittest
import numpy as np
import cv2, pymupdf
import exam_sheets as S, exam_omr as O

EXAM = {"id": "E7", "title": "مسابقة رقم 7 — الصف التاسع — رياضيات", "questions": [
    {"id": "q1", "label": "1", "type": "mcq", "options": ["a", "b", "c", "d"], "key": "B", "marks": 1},
    {"id": "q2", "label": "2", "type": "mcq", "options": ["a", "b", "c", "d"], "key": "D", "marks": 1},
    {"id": "q3", "label": "3", "type": "mcq", "options": ["a", "b", "c", "d"], "key": "A", "marks": 1},
    {"id": "q4", "label": "4", "type": "mcq", "options": ["a", "b", "c", "d"], "key": "C", "marks": 1},
    {"id": "w1", "label": "تمرين 1", "type": "written", "marks": 3},
    {"id": "w2", "label": "تمرين 2", "type": "written", "marks": 6},
    {"id": "w3", "label": "تمرين 3", "type": "written", "marks": 8}]}
STUDENT = {"key": "s15", "name": "محمد عمر", "klass": "التاسع أ", "number": 15}


def render(svg: str) -> np.ndarray:
    doc = pymupdf.open(stream=svg.encode(), filetype="svg")
    pix = doc[0].get_pixmap(matrix=pymupdf.Matrix(S.W / doc[0].rect.width, S.W / doc[0].rect.width), colorspace=pymupdf.csGRAY)
    return np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width).copy()


def fill(img, x, y, light=False):
    cv2.circle(img, (int(x), int(y)), S.R - 2, 120 if light else 55, -1)


def scan(pages):
    """Crooked, smaller, noisy, then a PDF — like a real school scanner."""
    doc = pymupdf.open()
    for im in pages:
        h, w = im.shape
        M = cv2.getRotationMatrix2D((w / 2, h / 2), 2.2, 0.88)
        M[:, 2] += (25, -18)
        im = cv2.warpAffine(im, M, (w, h), borderValue=245)
        im = np.clip(im.astype(int) + np.random.default_rng(1).normal(0, 9, im.shape), 0, 255).astype(np.uint8)
        ok, b = cv2.imencode(".jpg", im, [cv2.IMWRITE_JPEG_QUALITY, 70])
        pg = doc.new_page(width=595, height=842); pg.insert_image(pg.rect, stream=b.tobytes())
    return doc.tobytes()


class OMRTest(unittest.TestCase):
    def test_read_back_a_filled_crooked_scan(self):
        lay = S.layout(EXAM)
        self.assertGreaterEqual(len(lay["pages"]), 1)
        imgs = [render(S.page_svg(EXAM, lay, STUDENT, p + 1)) for p in range(len(lay["pages"]))]
        p1 = imgs[0]
        col = lay["id_grid"]
        for c, d in ((2, 0), (1, 1), (0, 5)):                     # number 015
            fill(p1, col[c][d]["x"], col[c][d]["y"] + 10)
        b = lay["mcq"]
        fill(p1, b[0]["x"][1], b[0]["y"] + 10)                   # q1: B (right)
        fill(p1, b[1]["x"][0], b[1]["y"] + 10)                   # q2: A (wrong)
        fill(p1, b[3]["x"][1], b[3]["y"] + 10); fill(p1, b[3]["x"][2], b[3]["y"] + 10)   # q4: two marks
        # q3 left blank; handwriting in the first box
        bx = lay["pages"][0]["boxes"][0] if lay["pages"][0]["boxes"] else lay["pages"][1]["boxes"][0]
        pg = 0 if lay["pages"][0]["boxes"] else 1
        cv2.putText(imgs[pg], "x = 3 + 4 = 7", (bx["x"] + 60, bx["y"] + 80), cv2.FONT_HERSHEY_SCRIPT_SIMPLEX, 1.6, 40, 3)
        pages = O.pages_from_upload(scan(imgs), "scan.pdf")
        self.assertEqual(len(pages), len(imgs))
        flat = [O.straighten(p) for p in pages]
        self.assertTrue(all(f is not None for f in flat), "corner squares found on every page")
        qr = O.read_qr(flat[0])
        self.assertEqual(qr, {"exam": "E7", "student": "s15", "page": 1})
        r = O.read_page(flat[0], lay, 1)
        self.assertEqual(r["number"], 15, "0-1-5 read as 15")
        self.assertEqual(r["mcq"]["q1"], {"choice": "B", "status": "ok"})
        self.assertEqual(r["mcq"]["q2"]["choice"], "A")
        self.assertEqual(r["mcq"]["q3"]["status"], "blank")
        self.assertEqual(r["mcq"]["q4"]["status"], "multiple")
        rb = O.read_page(flat[pg], lay, pg + 1)["boxes"]
        self.assertFalse(rb[bx["qid"]]["empty"])
        others = [q for q in rb if q != bx["qid"]]
        self.assertTrue(all(rb[q]["empty"] for q in others), "untouched boxes are seen as empty")
        # red pen: draws on the page and makes a PDF
        res = {"mcq": {"q1": {"correct": True, "key": "B"}, "q2": {"correct": False, "key": "D"}, "q3": {"correct": False, "key": "A"}, "q4": {"correct": False, "key": "C"}},
               "written": {"w1": {"mark": 2.75}, "w2": {"mark": 0}, "w3": {"mark": None, "review": True}}}
        red = O.red_pen(flat[0], lay, 1, res, (4.75, 20))
        self.assertGreater(int(((red[:, :, 2] > 180) & (red[:, :, 0] < 80)).sum()), 500, "red ink on the page")
        self.assertTrue(O.pdf_from_images([red]).startswith(b"%PDF"))
        cv2.imwrite("/tmp/graded_p1.png", red)

    def test_quarter_marks_format(self):
        self.assertEqual(O.fmt(2.75), "2.75"); self.assertEqual(O.fmt(2.6), "2.5"); self.assertEqual(O.fmt(3), "3")


if __name__ == "__main__":
    unittest.main()
