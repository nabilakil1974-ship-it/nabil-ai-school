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
import secrets
from datetime import timedelta
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import Boolean, Column, DateTime, Float, Integer, MetaData, String, Table, func, insert, inspect, select, text, update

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
MAIL_TRIES = 12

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
    Column("ref", String(24), nullable=True),                          # the teacher whose link brought the student
    Column("price_usd", Float, nullable=True),                         # what Whish charges (the code is worth amount_usd)
)

# Teachers who bring students: their link gives the student a discount, and the teacher a share of every payment (renewals too).
teachers = Table(
    "nabil_whish_teachers", _meta,
    Column("ref", String(24), primary_key=True),
    Column("name", String(80), nullable=False),
    Column("phone", String(20), nullable=False),                       # his Whish number: his own payments earn no share
    Column("secret_enc", String(400), nullable=False),                 # the key of his private page (encrypted, shown again to Ustaz Nabil)
    Column("active", Boolean, nullable=False),
    Column("visits", Integer, nullable=False, default=0),
    Column("told", Boolean, nullable=False, default=False),            # Ustaz Nabil was told his share reached the payout amount
    Column("created_at", DateTime(timezone=True), nullable=False),
)
payouts = Table(
    "nabil_whish_teacher_payouts", _meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("ref", String(24), nullable=False),
    Column("amount_usd", Float, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)
REF = r"^[a-z0-9][a-z0-9-]{2,23}$"


def _pct(name: str) -> float:
    try:
        v = float(os.getenv(name, "5"))
    except ValueError:
        return 5.0
    return v if 0 <= v <= 50 else 5.0


def discount() -> float:
    return _pct("WHISH_REF_DISCOUNT")


def share() -> float:
    return _pct("WHISH_REF_SHARE")


def payout_min() -> float:
    """Ustaz Nabil sends a teacher his share once it reaches this (20 $), not after every small payment."""
    try:
        v = float(os.getenv("WHISH_REF_PAYOUT_MIN", "20"))
    except ValueError:
        return 20.0
    return v if 1 <= v <= 1000 else 20.0


def phone_key(p: Any) -> str:
    """70114995 = 03…/0096170114995/+961 70 114 995: digits only, without the Lebanese prefix or the leading zero."""
    d = re.sub(r"\D", "", str(p or "").translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")))
    d = d[2:] if d.startswith("00") else d
    d = d[3:] if d.startswith("961") and len(d) >= 10 else d
    return d.lstrip("0")[:20]


def _engine():
    e = osk._engine()
    if not getattr(e, "_nabil_whish_ref", False):
        _meta.create_all(e, tables=[orders, teachers, payouts])
        cols = {c["name"] for c in inspect(e).get_columns("nabil_whish_orders")}
        for name, kind in (("ref", "VARCHAR(24)"), ("price_usd", "FLOAT")):   # the live table was made before them: added in place
            if name not in cols:
                with e.begin() as c:
                    c.execute(text(f"ALTER TABLE nabil_whish_orders ADD COLUMN {name} {kind}"))
        if "told" not in {c["name"] for c in inspect(e).get_columns("nabil_whish_teachers")}:
            with e.begin() as c:
                c.execute(text("ALTER TABLE nabil_whish_teachers ADD COLUMN told BOOLEAN NOT NULL DEFAULT FALSE"))
        e._nabil_whish_ref = True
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
            "createdAt": r.created_at.isoformat(), "paidAt": r.paid_at.isoformat() if r.paid_at else None,
            "ref": r.ref or "", "price": r.price_usd if r.price_usd is not None else r.amount_usd}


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
    ref: str = Field(default="", max_length=24)


def _teacher(c, ref: str):
    if not re.match(REF, ref or ""):
        return None
    return c.execute(select(teachers).where(teachers.c.ref == ref, teachers.c.active.is_(True))).first()


@router.post("/api/internal/whish/orders")
async def create_order(p: OrderIn, request: Request):
    """The price: the full amount, or with the teacher's discount when his link brought the student (now or on an earlier payment)."""
    wallet._server(request)
    phone = phone_key(p.phone)
    if len(phone) < 7:
        raise HTTPException(status_code=400, detail="رقم الهاتف غير صحيح.")
    amount = round(p.amount, 2)
    with _engine().begin() as c:
        t = _teacher(c, p.ref.strip().lower())
        if t is None:                                                  # a renewal without the link: the teacher of his last payment
            last = c.execute(select(orders.c.ref).where(orders.c.phone == phone, orders.c.ref.is_not(None)).order_by(orders.c.created_at.desc()).limit(1)).scalar()
            t = _teacher(c, last or "")
        price = round(amount * (100 - discount()) / 100, 2) if t is not None else amount
        c.execute(insert(orders).values(external_id=p.externalId, token_hash=p.tokenHash, name=p.name.strip() or None, phone=phone, email=p.email.strip(),
                                        amount_usd=amount, price_usd=price, ref=t.ref if t is not None else None,
                                        sandbox=p.sandbox, status="pending", mail_tries=0, created_at=osk._now()))
    return {"ok": True, "price": price, "amount": amount, "teacher": t.name if t is not None else ""}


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
                due = r.price_usd if r.price_usd is not None else r.amount_usd
                if p.amount is not None and abs(p.amount - due) > 0.005:
                    why = f"المبلغ عند Whish {p.amount:g}$ والطلب {due:g}$"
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
        tell = [t.ref for t in c.execute(select(teachers).where(teachers.c.active.is_(True), teachers.c.told.is_(False))).fetchall() if _stats(c, t)["ready"]]
    return {"ask": list(ask), "mail": list(mail), "tell": tell[:20]}


class TellIn(BaseModel):
    ref: str = Field(max_length=24)
    done: bool = False


@router.post("/api/internal/whish/tell")
async def tell_owner(p: TellIn, request: Request):
    """The platform tells Ustaz Nabil (by mail) that a teacher's share is ready: what to send, to which Whish number."""
    wallet._server(request)
    with _engine().begin() as c:
        t = c.execute(select(teachers).where(teachers.c.ref == p.ref)).first()
        if t is None:
            raise HTTPException(status_code=404, detail="ما في أستاذ بهالاسم.")
        if p.done:
            c.execute(update(teachers).where(teachers.c.ref == p.ref).values(told=True))
            return {"ok": True}
        v = _stats(c, t)
        return {"ok": True, "ref": t.ref, "name": t.name, "phone": t.phone, "due": v["due"], "ready": v["ready"]}


# ---------------- Ustaz Nabil ----------------
@router.get("/api/admin/whish/orders")
async def admin_orders(request: Request):
    auth_routes.require_admin(request)
    with _engine().connect() as c:
        rows = c.execute(select(orders).order_by(orders.c.created_at.desc()).limit(300)).fetchall()
    real = [r for r in rows if r.paid_at and not r.sandbox]
    return {"orders": [_view(r) for r in rows], "paid": len(real), "total": round(sum(r.price_usd if r.price_usd is not None else r.amount_usd for r in real), 2), "review": sum(r.status == "review" for r in rows)}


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


# ---------------- teachers' links ----------------
def _secret(t) -> str:
    return osk._cipher().decrypt(t.secret_enc.encode()).decode()


def _stats(c, t, private: bool = False) -> Dict[str, Any]:
    """Real paid orders through his link. His own payments get the discount but earn him nothing."""
    rows = c.execute(select(orders).where(orders.c.ref == t.ref, orders.c.status == "issued", orders.c.sandbox.is_(False)).order_by(orders.c.paid_at)).fetchall()
    seen, items, own = set(), [], 0
    for r in rows:
        if t.phone in (r.phone, r.payer_phone or ""):
            own += 1
            continue
        price = r.price_usd if r.price_usd is not None else r.amount_usd
        items.append({"at": (r.paid_at or r.created_at).isoformat(), "paid": price, "renewal": r.phone in seen, "share": round(price * share() / 100 + 1e-9, 2)})
        seen.add(r.phone)
    out = c.execute(select(func.coalesce(func.sum(payouts.c.amount_usd), 0.0)).where(payouts.c.ref == t.ref)).scalar() or 0.0
    earned = round(sum(i["paid"] for i in items) * share() / 100 + 1e-9, 2)
    v = {"ref": t.ref, "name": t.name, "active": t.active, "visits": t.visits, "students": len(seen), "payments": len(items), "renewals": sum(i["renewal"] for i in items),
         "total": round(sum(i["paid"] for i in items), 2), "earned": earned, "paidOut": round(out, 2), "due": round(earned - out, 2),
         "discount": discount(), "share": share(), "payoutMin": payout_min(), "ready": round(earned - out, 2) >= payout_min(), "items": items[::-1][:200]}
    if private:
        v.update(phone=t.phone, own=own, key=_secret(t))
    return v


class RefIn(BaseModel):
    ref: str = Field(max_length=24)
    visit: bool = False


@router.post("/api/internal/whish/ref")
async def ref_info(p: RefIn, request: Request):
    """The payment page: whose link is this, and the discount. A first visit from a browser is counted."""
    wallet._server(request)
    with _engine().begin() as c:
        t = _teacher(c, p.ref.strip().lower())
        if t is None:
            return {"ok": True, "active": False}
        if p.visit:
            c.execute(update(teachers).where(teachers.c.ref == t.ref).values(visits=teachers.c.visits + 1))
    return {"ok": True, "active": True, "ref": t.ref, "name": t.name, "discount": discount()}


class TeacherKey(BaseModel):
    ref: str = Field(max_length=24)
    key: str = Field(max_length=80)


@router.post("/api/internal/whish/teacher")
async def teacher_page(p: TeacherKey, request: Request):
    """The teacher's own page: his numbers only, no student's name, phone or email."""
    wallet._server(request)
    with _engine().connect() as c:
        t = c.execute(select(teachers).where(teachers.c.ref == p.ref.strip().lower())).first()
        if t is None or not p.key or not hmac.compare_digest(p.key.encode(), _secret(t).encode()):
            raise HTTPException(status_code=404, detail="الرابط غير صحيح.")
        return _stats(c, t)


class TeacherIn(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    phone: str = Field(min_length=6, max_length=30)
    ref: str = Field(default="", max_length=24)


def _add_teacher(c, name: str, phone: str, ref: str) -> Dict[str, Any]:
    if c.execute(select(teachers.c.ref).where(teachers.c.ref == ref)).first():
        raise HTTPException(status_code=409, detail="هالاسم مستعمل لأستاذ تاني.")
    key = secrets.token_urlsafe(18)
    c.execute(insert(teachers).values(ref=ref, name=name.strip(), phone=phone, secret_enc=osk._cipher().encrypt(key.encode()).decode(),
                                      active=True, visits=0, told=False, created_at=osk._now()))
    return {"ok": True, "ref": ref, "key": key, "name": name.strip()}


class JoinIn(BaseModel):
    name: str = Field(min_length=3, max_length=80)
    phone: str = Field(min_length=6, max_length=30)
    school: str = Field(default="", max_length=80)


@router.post("/api/internal/whish/join")
async def teacher_join(p: JoinIn, request: Request):
    """A teacher takes his two links himself. One link per Whish number; the key of his page is given once, here."""
    wallet._server(request)
    phone = phone_key(p.phone)
    if len(phone) < 7:
        raise HTTPException(status_code=400, detail="رقم Whish غير صحيح.")
    name = p.name.strip() + (" — " + p.school.strip() if p.school.strip() else "")
    with _engine().begin() as c:
        if c.execute(select(teachers.c.ref).where(teachers.c.phone == phone)).first():
            raise HTTPException(status_code=409, detail="هالرقم إلو رابط من قبل. إذا ضيّعت روابطك راسل الأستاذ نبيل على واتساب 70114995.")
        for _ in range(5):
            ref = "t" + secrets.token_hex(3)
            if not c.execute(select(teachers.c.ref).where(teachers.c.ref == ref)).first():
                return _add_teacher(c, name[:80], phone, ref)
    raise HTTPException(status_code=503, detail="جرّب كمان مرة.")


@router.get("/api/admin/whish/teachers")
async def admin_teachers(request: Request):
    auth_routes.require_admin(request)
    with _engine().connect() as c:
        rows = c.execute(select(teachers).order_by(teachers.c.created_at.desc())).fetchall()
        return {"teachers": [_stats(c, t, private=True) for t in rows], "discount": discount(), "share": share(), "payoutMin": payout_min(),
                "site": os.getenv("WHISH_PLATFORM_URL", "https://nabil-ai-tutor-preview.onrender.com").rstrip("/")}


@router.post("/api/admin/whish/teachers")
async def admin_add_teacher(p: TeacherIn, request: Request):
    auth_routes.require_admin(request)
    phone, ref = phone_key(p.phone), (p.ref.strip().lower() or "t" + secrets.token_hex(3))
    if len(phone) < 7:
        raise HTTPException(status_code=400, detail="رقم Whish تبع الأستاذ غير صحيح.")
    if not re.match(REF, ref):
        raise HTTPException(status_code=400, detail="اسم الرابط: أحرف إنكليزية صغيرة وأرقام، من 3 إلى 24.")
    with _engine().begin() as c:
        return {"ok": True, "ref": _add_teacher(c, p.name, phone, ref)["ref"]}


class PayoutIn(BaseModel):
    amount: float = Field(gt=0, le=10000)


@router.post("/api/admin/whish/teachers/{ref}/payout")
async def admin_payout(ref: str, p: PayoutIn, request: Request):
    """Ustaz Nabil sent the teacher his share himself (by Whish): written down here, nothing is paid from here."""
    auth_routes.require_admin(request)
    with _engine().begin() as c:
        if not c.execute(select(teachers.c.ref).where(teachers.c.ref == ref)).first():
            raise HTTPException(status_code=404, detail="ما في أستاذ بهالاسم.")
        c.execute(insert(payouts).values(ref=ref, amount_usd=round(p.amount, 2), created_at=osk._now()))
        c.execute(update(teachers).where(teachers.c.ref == ref).values(told=False))      # told again when the next 20 $ are ready
    return {"ok": True}


@router.post("/api/admin/whish/teachers/{ref}/{what}")
async def admin_teacher_switch(ref: str, what: str, request: Request):
    auth_routes.require_admin(request)
    if what not in ("stop", "start"):
        raise HTTPException(status_code=404, detail="Not found")
    with _engine().begin() as c:
        n = c.execute(update(teachers).where(teachers.c.ref == ref).values(active=what == "start")).rowcount
    if not n:
        raise HTTPException(status_code=404, detail="ما في أستاذ بهالاسم.")
    return {"ok": True}
