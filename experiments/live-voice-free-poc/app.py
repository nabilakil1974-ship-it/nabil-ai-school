"""Single-service web entrypoint for the isolated NABIL Live Voice demo."""
from pathlib import Path
from fastapi.responses import FileResponse
from token_server import app

PAGE = Path(__file__).with_name("index.html")

@app.get("/", include_in_schema=False)
async def home():
    return FileResponse(PAGE)

AVATAR = Path(__file__).with_name("nabil-avatar.png")

@app.get("/avatar.png", include_in_schema=False)
async def avatar():
    return FileResponse(AVATAR, media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})
