"""Small standalone host for NABIL AI's student-key PowerPoint Studio."""
from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from app.api.routes_powerpoint import router as powerpoint_router

app = FastAPI(title="NABIL AI Professional PowerPoint Studio")
app.include_router(powerpoint_router)


@app.get("/")
def home():
    return RedirectResponse(url="/powerpoint", status_code=307)


@app.get("/healthz")
def healthz():
    return {"status": "ok", "service": "nabil-powerpoint-studio"}
