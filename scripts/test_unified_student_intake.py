"""Static regression checks for the unified student intake path."""
from pathlib import Path
import unittest

GATEWAY = Path("app/services/ai_gateway.py")
CHAT = Path("app/api/routes_chat.py")
HOME_UI = Path("app/static/nabil_drive_home_requests_v1.js")


class UnifiedStudentIntakeTests(unittest.TestCase):
    def test_all_chat_inputs_reach_existing_upload_fields(self):
        route = CHAT.read_text("utf-8")
        self.assertIn('image: Optional[UploadFile] = File(None)', route)
        self.assertIn('document: Optional[UploadFile] = File(None)', route)
        self.assertIn('audio: Optional[UploadFile] = File(None)', route)

    def test_camera_capture_attaches_image_to_chat_request(self):
        ui = HOME_UI.read_text("utf-8")
        self.assertIn('cameraPicker.setAttribute("capture","environment")', ui)
        self.assertIn('body.set("image",pendingImage,pendingImage.name)', ui)
        self.assertIn('selectedImage=pendingImage', ui)

    def test_regular_student_chat_uses_bounded_fast_failover(self):
        gateway = GATEWAY.read_text("utf-8")
        route = CHAT.read_text("utf-8")
        self.assertIn("deadline = time.monotonic() + 50.0 if fast_lesson else None", gateway)
        self.assertIn("fast_lesson=True,", route)
        self.assertIn("FAST_LESSON_PROVIDER_BUDGET_EXHAUSTED", gateway)


if __name__ == "__main__":
    unittest.main()
