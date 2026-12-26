"""Google Form on the jobs page (26/12): title + «المحور | السؤال» lines → a script that makes the form in the student's own account."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fastapi import FastAPI
from fastapi.testclient import TestClient
import gform

app = FastAPI(); app.include_router(gform.router); client = TestClient(app)


def test_script_has_participant_page_and_axes():
    r = client.post("/api/jobs/google-form-script", json={"title": "استبيان عن التعليم عن بعد", "language": "ar",
        "questions": "- المحور الأول | أفهم الدروس عن بعد.\nالمحور الثاني | أتابع مع الأستاذ.\nسطر بلا فاصل"})
    assert r.status_code == 200 and r.json()["questions"] == 2
    s = r.json()["script"]
    assert "function createNabilResearchForm()" in s and "FormApp.create(spec.title)" in s
    assert "form.addTextItem().setTitle(a.name).setRequired(false)" in s and "addPageBreakItem" in s
    assert "\\u0627\\u0644\\u062c\\u0646\\u0633" in s          # الجنس, escaped like the rest of the spec


def test_refuses_without_title_or_questions():
    assert client.post("/api/jobs/google-form-script", json={"title": "قصير", "questions": "أ | ب"}).status_code == 422
    assert client.post("/api/jobs/google-form-script", json={"title": "استبيان عن التعليم عن بعد", "questions": "بلا فاصل"}).status_code == 422


def test_jobs_page_takes_the_student_to_google():
    h = (Path(__file__).resolve().parents[1] / "static" / "jobs.html").read_text(encoding="utf-8")
    for t in ("🟣 Google Form جاهز بحسابك", "📋 انسخ السكربت", "🚀 ضع السكربت هنا: افتح Google", "https://script.google.com/create", "/api/jobs/google-form-script"):
        assert t in h
