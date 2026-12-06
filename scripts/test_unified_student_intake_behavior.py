"""Behavioural regression for the unified student intake (/api/chat).

Unlike test_unified_student_intake (static string checks) this boots the real
FastAPI app on a throw-away SQLite file with a fake AI gateway and sends real
multipart requests: text, voice, camera/image, PDF and Word. It never contacts
an AI provider and never touches the production or archive database.
"""
import hashlib, io, os, shutil, subprocess, sys, tempfile, types, unittest, warnings

warnings.filterwarnings("ignore")
_TMP = tempfile.mkdtemp(prefix="nabil_intake_")
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(_TMP, "intake.db")
os.environ["NABIL_CONTROL_DB"] = os.path.join(_TMP, "control.db")
os.environ["NABIL_MESSAGES_PER_MINUTE"] = "1000"  # the rate limiter itself is not under test here
sys.path.insert(0, os.getcwd())
try:  # the multilingual embedding model is irrelevant here and very large
    import sentence_transformers  # noqa: F401
except Exception:
    stub = types.ModuleType("sentence_transformers")
    stub.SentenceTransformer = type("SentenceTransformer", (), {"__init__": lambda *a, **k: None})
    sys.modules["sentence_transformers"] = stub

from fastapi.testclient import TestClient  # noqa: E402
import app.main as nabil_main  # noqa: E402
import app.api.routes_chat as routes_chat  # noqa: E402
from app.db.session import SessionLocal  # noqa: E402
from app.db.models import Message, StudentAttachment  # noqa: E402

SECRET_LEAK = "Groq 401 invalid key sk-LEAK123 at https://api.groq.com/openai/v1 (/app/services/ai_gateway.py)"


class FakeGateway:
    mode = "ok"
    seen = []

    def generate(self, **kw):
        FakeGateway.seen.append(kw)
        if FakeGateway.mode == "fail":
            raise RuntimeError(SECRET_LEAK)
        return "جواب الأستاذ نبيل: " + str(kw["messages"][-1]["content"])[:60]

    def transcribe(self, audio_bytes, filename):
        if FakeGateway.mode == "fail":
            raise RuntimeError(SECRET_LEAK)
        return "ما هو قانون أوم؟"


routes_chat.get_ai_gateway = lambda: FakeGateway()
client = TestClient(nabil_main.app)


def post(files=None, **data):
    form = {"student_id": "intake-student", "grade": "9", "subject": "physics", "language": "العربية"}
    form.update(data)
    return client.post("/api/chat", data=form, files=files)


def docx_bytes():
    import docx
    d = docx.Document(); d.add_paragraph("تمرين 1: احسب المقاومة U=12 V و I=3 A")
    b = io.BytesIO(); d.save(b); return b.getvalue()


def pdf_bytes():
    import fitz
    p = fitz.open(); p.new_page().insert_text((72, 72), "Exercise 1: compute R if U=12 V and I=3 A")
    return p.tobytes()


def jpeg_bytes():
    from PIL import Image
    b = io.BytesIO(); Image.new("RGB", (40, 40), "white").save(b, "JPEG"); return b.getvalue()


class UnifiedIntakeBehaviour(unittest.TestCase):
    def setUp(self):
        FakeGateway.mode = "ok"; FakeGateway.seen = []

    def test_text_replies_as_teacher_without_internal_details(self):
        r = post(message="ما هو قانون أوم؟")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("جواب الأستاذ نبيل", r.json()["reply"])
        self.assertTrue(FakeGateway.seen and FakeGateway.seen[0].get("fast_lesson") is True)

    def test_voice_is_transcribed_and_saved_with_metadata(self):
        data = b"\x1aE\xdf\xa3" + b"0" * 600
        r = post(files={"audio": ("v.webm", data, "audio/webm")})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["transcribed_text"], "ما هو قانون أوم؟")
        self._assert_attachment(r.json()["conversation_id"], "audio", data)

    def test_camera_image_reaches_the_model_and_is_recorded(self):
        data = jpeg_bytes()
        r = post(files={"image": ("camera.jpg", data, "image/jpeg")})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(any(k.get("image_bytes") for k in FakeGateway.seen))
        self._assert_attachment(r.json()["conversation_id"], "image", data)

    def test_pdf_and_word_text_is_extracted_and_saved(self):
        for name, data, mime in (("ex.pdf", pdf_bytes(), "application/pdf"),
                                 ("ex.docx", docx_bytes(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")):
            with self.subTest(name):
                r = post(files={"document": (name, data, mime)})
                self.assertEqual(r.status_code, 200, r.text)
                cid = r.json()["conversation_id"]
                self._assert_attachment(cid, "document", data)
                with SessionLocal() as db:
                    saved = [m.content for m in db.query(Message).filter_by(conversation_id=cid, role="student")]
                self.assertTrue(any("STUDENT-UPLOADED DOCUMENT" in t and ("U=12" in t) for t in saved), saved)

    def test_conversation_continues_across_messages(self):
        first = post(message="السؤال الأول").json()["conversation_id"]
        second = post(message="السؤال الثاني", conversation_id=first).json()["conversation_id"]
        self.assertEqual(first, second)
        with SessionLocal() as db:
            self.assertEqual(db.query(Message).filter_by(conversation_id=first, role="student").count(), 2)

    def test_oversized_and_unsupported_uploads_are_rejected(self):
        big = b"0" * (12 * 1024 * 1024 + 10)
        self.assertEqual(post(files={"audio": ("v.webm", big, "audio/webm")}).status_code, 413)
        self.assertEqual(post(files={"image": ("c.jpg", big, "image/jpeg")}).status_code, 413)
        self.assertEqual(post(files={"document": ("x.exe", b"MZ", "application/octet-stream")}).status_code, 400)

    def test_provider_failures_never_leak_connection_details(self):
        FakeGateway.mode = "fail"
        for files in (None, {"audio": ("v.webm", b"\x1aE\xdf\xa3" + b"0" * 600, "audio/webm")}):
            r = post(files=files, message="سؤال")
            body = r.text.lower()
            for secret in ("sk-leak", "groq", "api.groq.com", "ai_gateway.py", "traceback"):
                self.assertNotIn(secret, body, r.text)

    def test_safe_error_helper_keeps_own_arabic_messages_only(self):
        keep = routes_chat._student_safe_error(ValueError("التسجيل طويل جدًا."), "عام")
        self.assertEqual(keep, "التسجيل طويل جدًا.")
        self.assertEqual(routes_chat._student_safe_error(RuntimeError(SECRET_LEAK), "عام"), "عام")
        self.assertEqual(routes_chat._student_safe_error(RuntimeError("خطأ http 500 من groq"), "عام"), "عام")

    def test_retry_with_same_request_id_does_not_call_the_model_twice(self):
        FakeGateway.seen = []
        headers = {"X-Client-Request-Id": "retry-test-1"}
        form = {"student_id": "intake-student", "grade": "9", "subject": "physics", "message": "سؤال مع إعادة محاولة"}
        first = client.post("/api/chat", data=form, headers=headers)
        again = client.post("/api/chat", data=form, headers=headers)
        self.assertEqual((first.status_code, again.status_code), (200, 200))
        self.assertEqual(first.json()["reply"], again.json()["reply"])
        self.assertEqual(again.headers.get("x-nabil-replayed"), "1")
        self.assertEqual(len(FakeGateway.seen), 1, "second attempt must be answered from the stored reply")

    def test_failed_request_with_request_id_stays_retryable(self):
        headers = {"X-Client-Request-Id": "retry-test-2"}
        form = {"student_id": "intake-student", "grade": "9", "subject": "physics", "message": "سؤال سيفشل ثم ينجح"}
        FakeGateway.mode = "fail"
        self.assertNotEqual(client.post("/api/chat", data=form, headers=headers).status_code, 200)
        FakeGateway.mode = "ok"
        ok = client.post("/api/chat", data=form, headers=headers)
        self.assertEqual(ok.status_code, 200, ok.text)
        self.assertIn("جواب الأستاذ نبيل", ok.json()["reply"])

    def test_every_static_script_parses(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node unavailable")
        root = os.path.join("app", "static")
        bad = [f for f in sorted(os.listdir(root)) if f.endswith(".js")
               and subprocess.run([node, "--check", os.path.join(root, f)], capture_output=True).returncode != 0]
        self.assertEqual(bad, [], "JavaScript files with syntax errors: %s" % bad)

    def _assert_attachment(self, cid, kind, data):
        with SessionLocal() as db:
            rows = db.query(StudentAttachment).filter_by(conversation_id=cid, kind=kind).all()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].sha256, hashlib.sha256(data).hexdigest())
        self.assertEqual(rows[0].size_bytes, len(data))


if __name__ == "__main__":
    try:
        unittest.main(exit=False)
    finally:
        shutil.rmtree(_TMP, ignore_errors=True)
