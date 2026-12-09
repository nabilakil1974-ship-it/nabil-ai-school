"""Minimal token service for the isolated NABIL Live Voice demo.

Run over HTTPS. Keep LiveKit API credentials in server environment variables.
"""
import os
import time
import secrets

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from livekit import api

app = FastAPI(title="NABIL Live Voice Token Service")

# Restrict this list to the exact HTTPS origin serving index.html.
allowed_origins = [
    item.strip()
    for item in os.getenv("ALLOWED_ORIGINS", "").split(",")
    if item.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=False,
    allow_methods=["POST", "GET"],
    allow_headers=["Content-Type"],
)


class TokenRequest(BaseModel):
    room: str = Field(min_length=8, max_length=80, pattern=r"^[a-zA-Z0-9_-]+$")


@app.get("/health")
async def health():
    configured = all(
        os.getenv(key)
        for key in ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET")
    )
    return {"ok": True, "configured": configured}


@app.post("/token")
async def create_token(body: TokenRequest):
    api_key = os.getenv("LIVEKIT_API_KEY")
    api_secret = os.getenv("LIVEKIT_API_SECRET")
    if not api_key or not api_secret or not os.getenv("LIVEKIT_URL"):
        raise HTTPException(status_code=503, detail="LiveKit server is not configured")

    identity = "student-" + secrets.token_hex(8)
    token = (
        api.AccessToken(api_key, api_secret)
        .with_identity(identity)
        .with_name("NABIL Student")
        .with_ttl(10 * 60)
        .with_grants(
            api.VideoGrants(
                room_join=True,
                room=body.room,
                can_publish=True,
                can_subscribe=True,
                can_publish_data=True,
            )
        )
    )
    return {
        "url": os.environ["LIVEKIT_URL"],
        "token": token.to_jwt(),
        "identity": identity,
        "expires_in": 600,
    }
