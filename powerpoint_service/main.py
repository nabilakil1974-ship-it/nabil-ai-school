"""Compatibility redirect to the same-origin student-key PowerPoint Studio."""
from fastapi import FastAPI
from fastapi.responses import RedirectResponse

app = FastAPI(title="NABIL AI Professional PowerPoint Studio")


@app.get("/")
@app.get("/powerpoint")
def studio_redirect():
    return RedirectResponse(url="https://nabil-openrouter-ali.onrender.com/powerpoint", status_code=307)


@app.get("/healthz")
def healthz():
    return {"status": "ok", "service": "nabil-powerpoint-studio-redirect"}
