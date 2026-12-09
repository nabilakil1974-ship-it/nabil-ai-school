"""Single-service web entrypoint for the isolated NABIL Live Voice demo."""
from pathlib import Path
from fastapi.responses import FileResponse
from token_server import app

PAGE = Path(__file__).with_name("index.html")

@app.get("/", include_in_schema=False)
async def home():
    return FileResponse(PAGE)
