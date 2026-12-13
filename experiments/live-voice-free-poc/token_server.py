"""Secure token service and explicit NABIL agent dispatch."""
import os
import secrets
from datetime import timedelta
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from livekit import api

app = FastAPI(title="NABIL Live Voice Token Service")

class TokenRequest(BaseModel):
    room: str = Field(min_length=8, max_length=80, pattern=r"^[a-zA-Z0-9_-]+$")

@app.get("/health")
async def health():
    required = ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET")
    missing = [key for key in required if not os.getenv(key)]
    return {"ok": True, "configured": not missing, "missing": missing}

@app.post("/token")
async def create_token(body: TokenRequest):
    # 13/12/2026: Ustaz Nabil stopped LiveKit (its free inference credit ran out and it routed through regions he refuses).
    # No new LiveKit room is opened; talking about the board now happens on the platform itself (browser voice, free).
    if os.getenv("NABIL_LIVEKIT_ENABLED", "off").strip().lower() != "on":
        raise HTTPException(status_code=410, detail="المحادثة الصوتية صارت من داخل منصة الأستاذ نبيل نفسها. افتح المنصة واضغط زر المحادثة 🗣")
    api_key = os.getenv("LIVEKIT_API_KEY")
    api_secret = os.getenv("LIVEKIT_API_SECRET")
    livekit_url = os.getenv("LIVEKIT_URL")
    if not api_key or not api_secret or not livekit_url:
        raise HTTPException(status_code=503, detail="LiveKit server is not configured")
    identity = "student-" + secrets.token_hex(8)
    room_config = api.RoomConfiguration(agents=[api.RoomAgentDispatch(agent_name="nabil-live-voice")])
    token = (
        api.AccessToken(api_key, api_secret)
        .with_identity(identity)
        .with_name("NABIL Student")
        .with_ttl(timedelta(minutes=10))
        .with_grants(api.VideoGrants(room_join=True, room=body.room, can_publish=True, can_subscribe=True, can_publish_data=True))
        .with_room_config(room_config)
    )
    return {"url": livekit_url, "token": token.to_jwt(), "identity": identity, "expires_in": 600}
