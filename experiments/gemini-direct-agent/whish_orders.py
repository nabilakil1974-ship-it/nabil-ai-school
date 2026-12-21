"""Whish payments → activation codes. The permanent record (PostgreSQL) and the only place that decides a code may be made.

The platform's server talks to Whish; this service keeps every order, and makes ONE code per paid order:
* the student gives phone + email + amount; Whish itself says later who paid (never the student, never the callback);
* paid and the payer's phone = the phone given → the code is made with exactly the paid amount;
* paid from another phone, or Whish gives no phone / another amount → «review»: Ustaz Nabil approves or refuses, the money is never lost;
* a sandbox (test) order never makes a key or a real code: its money is not real.
"""
from __future__ import annotations

import asyncio
import os
import hmac
import re
from datetime import timedelta
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import Boolean, Column, DateTime, Float, Integer, MetaData, String, Table, insert, select, update

import auth_routes
import openrouter_student_keys as osk
import wallet

router = APIRouter()
_meta = MetaData()
_lock = asyncio.Lock()
MAX_USD = 500.0


def _min_usd() -> float:
    """5 $ unless WHISH_MIN_USD says otherwise (1 $ for a live test; Whish itself takes 1 $ at least)."""
    try:
        m = float(os.getenv("WHISH_MIN_USD", "5"))
    except ValueError:
        return 5.0
    return m if 1.0 <= m <= MAX_USD else 5.0


MIN_USD = _min_usd()
TEST_CODE = "NBL-TEST-TEST"
MAIL_TRIES = 6

orders = Table(
    "nabil_whish_orders", _meta,
    Column("external_id", String(40), primary_key=True),
    Column("token_hash", String(64), nullable=False),                  # the buyer's browser proves the order is his
    Column("name", String(80), nullable=True),
    Column("phone", String(20), nullable=False),                       # normalised
    Column("email", String(254), nullable=False),
    Column("amount_usd", Float, nullable=False),
    Column("sandbox", Boolean, nullable=False),
    Column("status", String(12), nullable=False),                      # pending / failed / paid / review / rejected / issued
    Column("payer_phone", String(20), nullable=True),
    Column("reason", String(200), nullable=True),
    Column("code_id", Integer, nullable=True),
    Column("mail_tries", Integer, nullable=False, default=0),
    Column("mail_error", String(200), nullable=True),
    Column("emailed_at", DateTime(timezone=True), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("paid_at", DateTime(timezone=True), nullable=True),
)


def phone_key(p: Any) -> str:
    """70114995 = 03…/0096170114995/+961 70 114 995: digits only, without the Lebanese prefix or the leading zero."""
    d = re.sub(r"\D", "", str(p or "").translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")))
    d = d[2:] if d.startswith("00") else d
    d = d[3:] if d.startswith("961") and len(d) >= 10 else d
    return d.lstrip("0")[:20]


def _engine():
    e = osk._engine()
    _meta.create_all(e, tables=[orders])
    return e


def _get(conn, xid: str):
    r = conn.execute(select(orders).where(orders.c.external_id == xid)).first()
    if r is None:
        raise HTTPException(status_code=404, detail="ما في طلب بهالرقم.")
    return r


def _code_of(r) -> str:
    if r.status != "issued":
        return ""
    if r.sandbox:
        return TEST_CODE
    with _engine().connect() as c:
        row = c.execute(select(osk._codes.c.code_encrypted).where(osk._codes.c.id == r.code_id)).first()
    return osk._cipher().decrypt(row[0].encode()).decode() if row else ""


def _view(r) -> Dict[str, Any]:
    return {"externalId": r.external_id, "name": r.name or "", "phone": r.phone, "email": r.email, "amount": r.amount_usd, "sandbox": r.sandbox,
            "status": r.status, "payerPhone": r.payer_phone or "", "reason": r.reason or "", "code": _code_of(r),
            "emailed": r.emailed_at is not None, "mailTries": r.mail_tries, "mailError": r.mail_error or "",
            "createdAt": r.created_at.isoformat(), "paidAt": r.paid_at.isoformat() if r.paid_at else None}


async def _make_code(r) -> int:
    """One code for this order, whatever happens in between: a try that died is closed before the next one starts."""
    for n in range(1, 30):
        rid = f"whish-{r.external_id}-{n}"
        with _engine().connect() as c:
            old = c.execute(select(osk._codes).where(osk._codes.c.request_id == rid)).first()
        if old is not None and old.status == "failed":
            continue
        if old is not None and old.status == "creating":                # the service stopped in the middle of it
            if old.key_name:
                await osk._disable_orphan(osk._management_key(), old.key_name)
            with _engine().begin() as c:
                c.execute(update(osk._codes).where(osk._codes.c.id == old.id).values(status="failed"))
            continue
        if old is not None:
            return old.id
        view = await osk.issue_code(osk.CreateRequest.model_construct(package="ALL", amount=r.amount_usd, request_id=rid, student_name=r.name or r.email, phone=r.phone))
        return view["id"]
    raise HTTPException(status_code=502, detail="ما قدرت أعمل الكود بعد عدة محاولات.")


async def _issue(xid: str, *statuses: str) -> None:
    """Called with the lock held."""
    with _engine().connect() as c:
        r = _get(c, xid)
    if r.status not in statuses:
        return
    cid = None if r.sandbox else await _make_code(r)
    with _engine().begin() as c:
        c.execute(update(orders).where(orders.c.external_id == xid).values(status="issued", code_id=cid, mail_tries=0, mail_error=None))


# ---------------- the platform's server (shared secret) ----------------
class OrderIn(BaseModel):
    externalId: str = Field(pattern=r"^\d{12,18}$")
    tokenHash: str = Field(pattern=r"^[0-9a-f]{64}$")
    name: str = Field(default="", max_length=80)
    phone: str = Field(min_length=6, max_length=30)
    email: str = Field(min_length=5, max_length=254, pattern=r"^[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+$")
    amount: float = Field(ge=MIN_USD, le=MAX_USD)
    sandbox: bool


@router.post("/api/internal/whish/orders")
async def create_order(p: OrderIn, request: Request):
    wallet._server(request)
    phone = phone_key(p.phone)
    if len(phone) < 7:
        raise HTTPException(status_code=400, detail="رقم الهاتف غير صحيح.")
    with _engine().begin() as c:
        c.execute(insert(orders).values(external_id=p.externalId, token_hash=p.tokenHash, name=p.name.strip() or None, phone=phone, email=p.email.strip(),
                                        amount_usd=round(p.amount, 2), sandbox=p.sandbox, status="pending", mail_tries=0, created_at=osk._now()))
    return {"ok": True}


class OrderRef(BaseModel):
    externalId: str = Field(pattern=r"^\d{12,18}$")
    tokenHash: str = Field(default="", max_length=64)


@router.post("/api/internal/whish/order")
async def read_order(p: OrderRef, request: Request):
    """With the buyer's token: his order and, once made, his code. Without it: the state only."""
    wallet._server(request)
    with _engine().connect() as c:
        r = _get(c, p.externalId)
    v = _view(r)
    v["owner"] = bool(p.tokenHash) and hmac.compare_digest(p.tokenHash, r.token_hash)
    return v


class SettleIn(BaseModel):
    externalId: str = Field(pattern=r"^\d{12,18}$")
    status: str = Field(pattern="^(success|failed)$")                  # what Whish's own status answered, never the callback
    sandbox: bool
    payerPhone: str = Field(default="", max_length=40)
    amount: Optional[float] = None                                     # when Whish gives it


@router.post("/api/internal/whish/settle")
async def settle_order(p: SettleIn, request: Request):
    wallet._server(request)
    async with _lock:
        with _engine().begin() as c:
            r = _get(c, p.externalId)
            if r.sandbox != p.sandbox:
                raise HTTPException(status_code=409, detail="وضع الدفع تغيّر بعد إنشاء الطلب.")
            if p.status == "failed":
                if r.status == "pending":
                    c.execute(update(orders).where(orders.c.external_id == p.externalId).values(status="failed"))
            elif r.status in ("pending", "failed"):
                payer, why = phone_key(p.payerPhone), ""
                if p.amount is not None and abs(p.amount - r.amount_usd) > 0.005:
                    why = f"المبلغ عند Whish {p.amount:g}$ والطلب {r.amount_usd:g}$"
                elif not payer:
                    why = "Whish ما عطت رقم الدافع"
                elif payer != r.phone:
                    why = "رقم الدافع غير الرقم المكتوب"
                c.execute(update(orders).where(orders.c.external_id == p.externalId).values(
                    status="review" if why else "paid", reason=why or None, payer_phone=payer or None, paid_at=osk._now()))
        await _issue(p.externalId, "paid")                              # also finishes a paid order whose code could not be made before
    with _engine().connect() as c:
        return _view(_get(c, p.externalId))


class MailedIn(BaseModel):
    externalId: str = Field(pattern=r"^\d{12,18}$")
    ok: bool
    error: str = Field(default="", max_length=400)


@router.post("/api/internal/whish/emailed")
async def emailed(p: MailedIn, request: Request):
    wallet._server(request)
    with _engine().begin() as c:
        _get(c, p.externalId)
        c.execute(update(orders).where(orders.c.external_id == p.externalId, orders.c.emailed_at.is_(None)).values(
            emailed_at=osk._now() if p.ok else None, mail_tries=orders.c.mail_tries + 1, mail_error=None if p.ok else p.error[:200]))
    return {"ok": True}


@router.post("/api/internal/whish/open")
async def open_orders(request: Request):
    """What the platform must still look after: orders Whish may have been paid for, codes made but not mailed yet."""
    wallet._server(request)
    since = osk._now() - timedelta(days=3)
    with _engine().connect() as c:
        ask = c.execute(select(orders.c.external_id).where(orders.c.status.in_(("pending", "paid")), (orders.c.created_at > since) | (orders.c.status == "paid"))
                        .order_by(orders.c.created_at.desc()).limit(50)).scalars().all()
        mail = c.execute(select(orders.c.external_id).where(orders.c.status == "issued", orders.c.emailed_at.is_(None), orders.c.mail_tries < MAIL_TRIES).limit(20)).scalars().all()
    return {"ask": list(ask), "mail": list(mail)}


# ---------------- Ustaz Nabil ----------------
@router.get("/api/admin/whish/orders")
async def admin_orders(request: Request):
    auth_routes.require_admin(request)
    with _engine().connect() as c:
        rows = c.execute(select(orders).order_by(orders.c.created_at.desc()).limit(300)).fetchall()
    real = [r for r in rows if r.paid_at and not r.sandbox]
    return {"orders": [_view(r) for r in rows], "paid": len(real), "total": round(sum(r.amount_usd for r in real), 2), "review": sum(r.status == "review" for r in rows)}


@router.post("/api/admin/whish/orders/{xid}/{what}")
async def admin_decide(xid: str, what: str, request: Request):
    auth_routes.require_admin(request)
    async with _lock:
        with _engine().connect() as c:
            r = _get(c, xid)
        if what == "approve" and r.status in ("review", "paid"):
            await _issue(xid, "review", "paid")
        elif what == "reject" and r.status == "review":
            with _engine().begin() as c:
                c.execute(update(orders).where(orders.c.external_id == xid).values(status="rejected"))
        elif what == "resend" and r.status == "issued":
            with _engine().begin() as c:
                c.execute(update(orders).where(orders.c.external_id == xid).values(emailed_at=None, mail_tries=0, mail_error=None))
        else:
            raise HTTPException(status_code=409, detail="هالطلب مش بهالحالة.")
    with _engine().connect() as c:
        return _view(_get(c, xid))
