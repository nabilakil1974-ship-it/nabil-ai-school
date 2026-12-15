"""Admin-only creation of the first per-student OpenRouter key (Ali)."""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timezone

import httpx
from cryptography.fernet import Fernet, InvalidToken
from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import Column, DateTime, Float, MetaData, String, Table, select, insert

import auth_routes

router = APIRouter()
_lock = asyncio.Lock()
_meta = MetaData()
_keys = Table(
    "openrouter_student_keys", _meta,
    Column("name", String(80), primary_key=True),
    Column("key_hash", String(128), nullable=False, unique=True),
    Column("encrypted_key", String(2048), nullable=False),
    Column("spend_limit_usd", Float, nullable=False),
    Column("limit_reset", String(16), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
)


def _cipher() -> Fernet:
    value = os.getenv("NABIL_SECRET_ENCRYPTION_KEY", "").strip()
    if not value:
        raise HTTPException(status_code=503, detail="يلزم إعداد NABIL_SECRET_ENCRYPTION_KEY قبل إنشاء المفتاح.")
    try:
        return Fernet(value.encode("ascii"))
    except Exception:
        raise HTTPException(status_code=503, detail="مفتاح التشفير غير صالح.")


@router.post("/api/admin/openrouter/keys/ali")
async def create_ali_key(request: Request):
    auth_routes.require_admin(request)
    management_key = os.getenv("OPENROUTER_MANAGEMENT_KEY", "").strip()
    if not management_key:
        raise HTTPException(status_code=503, detail="OPENROUTER_MANAGEMENT_KEY غير مضبوط.")
    cipher = _cipher()
    engine = auth_routes.store().engine

    # One-time pilot: never silently create a second key if this endpoint is clicked again.
    async with _lock:
        _meta.create_all(engine, tables=[_keys])
        with engine.connect() as conn:
            existing = conn.execute(select(_keys.c.name).where(_keys.c.name == "Ali")).first()
        if existing:
            raise HTTPException(status_code=409, detail="مفتاح Ali موجود مسبقاً. لن ننشئ مفتاحاً ثانياً.")

        payload = {"name": "Ali", "limit": 1, "limit_reset": None, "include_byok_in_limit": False}
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                response = await client.post(
                    "https://openrouter.ai/api/v1/keys",
                    headers={"Authorization": f"Bearer {management_key}", "Content-Type": "application/json"},
                    json=payload,
                )
        except httpx.HTTPError:
            raise HTTPException(status_code=502, detail="تعذّر الاتصال بـ OpenRouter؛ تحقّق من الحالة قبل إعادة المحاولة.")
        if response.status_code not in (200, 201):
            # Do not expose response bodies: they can contain account details.
            raise HTTPException(status_code=502, detail=f"رفض OpenRouter إنشاء المفتاح (HTTP {response.status_code}).")
        try:
            body = response.json()
            data = body["data"]
            plaintext = body["key"]
            key_hash = data["hash"]
            if data.get("name") != "Ali" or float(data.get("limit")) != 1.0 or data.get("limit_reset") is not None:
                raise ValueError("returned settings differ")
            encrypted = cipher.encrypt(plaintext.encode("utf-8")).decode("ascii")
        except Exception:
            raise HTTPException(status_code=502, detail="استجابة OpenRouter غير مكتملة أو إعدادات المفتاح غير مطابقة؛ راجع لوحة OpenRouter.")

        try:
            with engine.begin() as conn:
                conn.execute(insert(_keys).values(
                    name="Ali", key_hash=key_hash, encrypted_key=encrypted,
                    spend_limit_usd=1.0, limit_reset=None, created_at=datetime.now(timezone.utc),
                ))
        except Exception:
            # Never return a plaintext key that we failed to record securely.
            raise HTTPException(status_code=500, detail="أُنشئ المفتاح لدى OpenRouter لكن تعذّر حفظ سجلّه بأمان. راجع لوحة OpenRouter ولا تنشئ نسخة ثانية.")

    # Plaintext is returned only in this successful creation response.
    return {"name": "Ali", "key": plaintext, "limit": 1, "limit_reset": None, "created": True}
