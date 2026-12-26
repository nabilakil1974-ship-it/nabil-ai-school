"""NABIL wallet: one balance per activation code (a student's or a teacher's), for every service on the platform.

* Every AI request carries the code. It is charged at the PAID market price even when the free Gemini quota served it
  (the free part is the platform's profit). Fixed-price services (lesson preparation, exam, grading, timetable, saved
  lessons, ready exams, question models) are charged their price.
* One ledger per code: what OpenRouter itself spent on the code's own key + what the platform charged. What is left =
  the code's allowance − both − what is reserved right now.
* Before a request: the balance is checked here on the server; if it is not enough → 402 «اطلب كود جديد — 70114995».
* The charge is silent: the student only sees «الباقي من رصيدك» go down from 100 %. A service that may take a tenth or more of what is
  left is confirmed first (409 need_approval), as a share of the balance. Money, tokens and models are shown to Ustaz Nabil only.
* hold → settle(ok) charges once; the same operation id can never be charged twice. A failure has no profit in it, but what OpenRouter
  really took for the attempt stays on the code that asked for it (20/12: «نحن ما نتكلف شيء»); nothing spent → nothing taken.
* Things ready on the platform cost nothing to open: their price is 2 × what OpenRouter would take to make them (`real` below).
* Ustaz Nabil's rule (20/12, it was ×3): every price = 2 × what OpenRouter really took. `multiplier` is that 2. What is
  reserved before a service starts is only a reservation: the price is exactly 2 × the measured cost, not less and not more (only a
  `cap`, or the end of the balance, can make it smaller). A cost that OpenRouter gives late (voice) is corrected when it comes.
* `cap` is a hard price per unit whatever the cost was: grading never passes 0.08 $ a student (30 students = 2.4 $
  at most), and never goes under the cost itself.
* Prices and market rates are edited from the admin page (stored in the database, defaults below).
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import hmac
import json
import math
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import (Column, DateTime, Float, Integer, MetaData, String, Table, Text, UniqueConstraint, insert, select,
                        update)

import auth_routes
import openrouter_student_keys as osk

router = APIRouter()
_meta = MetaData()
_lock = asyncio.Lock()

NEW_CODE = "خلص رصيدك. اطلب كود جديد — 70114995 (الأستاذ نبيل، واتساب)"

ops = Table(
    "nabil_wallet_ops", _meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("code_id", Integer, nullable=False, index=True),
    Column("op_id", String(120), nullable=False),
    Column("service", String(32), nullable=False),
    Column("units", Float, nullable=False),
    Column("held_usd", Float, nullable=False),                  # reserved before the request
    Column("price_usd", Float, nullable=True),                  # what the student/teacher paid in the end
    Column("real_cost_usd", Float, nullable=True),              # what it really cost us (0 on the free Gemini quota)
    Column("key_cost_usd", Float, nullable=True),               # part already spent on the code's own OpenRouter key
    Column("platform_usd", Float, nullable=True),               # price − key_cost: charged by the platform on top
    Column("provider", String(40), nullable=True),
    Column("model", String(80), nullable=True),
    Column("status", String(12), nullable=False),               # held / charged / released
    Column("expires_at", DateTime(timezone=True), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("settled_at", DateTime(timezone=True), nullable=True),
    UniqueConstraint("code_id", "op_id", name="uq_wallet_op"),
)
settings = Table(
    "nabil_wallet_settings", _meta,
    Column("key", String(40), primary_key=True),
    Column("value", Text, nullable=False),
)

# kind "fixed": approved first, per pack of `per` units. `real` = the expected real cost of one pack, used until there are
#   measured operations; price = multiplier × real unless a `price` is set by hand (then exactly that price).
# kind "metered": multiplier × what the request really cost. `max` only limits how much is reserved while it runs.
DEFAULT_PRICES: Dict[str, Dict[str, Any]] = {
    "lesson_prep":    {"label": "تحضير درس", "kind": "fixed", "price": None, "per": 1, "unit": "تحضير", "need": "prep", "real": 0.03},
    "ready_prep":     {"label": "تحضير جاهز", "kind": "fixed", "price": None, "per": 1, "unit": "تحضير", "need": "lessons", "real": 0.03},
    "powerpoint":     {"label": "عرض PowerPoint", "kind": "fixed", "price": None, "per": 1, "unit": "عرض", "need": "prep", "real": 0.35, "cap": 2.0, "hold": 2.0},
    "powerpoint_pics": {"label": "عرض PowerPoint مع صور", "kind": "fixed", "price": None, "per": 1, "unit": "عرض", "need": "prep", "real": 0.50, "cap": 2.0, "hold": 2.0},      # never above 2 $ for the student (20/12)
    "exam_make":      {"label": "مسابقة (أسئلة + أسس التصحيح)", "kind": "fixed", "price": None, "per": 1, "unit": "مسابقة", "need": "exams", "real": 0.025},
    # one student's copy, whatever he wrote up to 6 pages: two light readings, the open exercises once more on a stronger model, inside
    # a hard budget (exams.py). Token estimate, not yet measured live. `cap`: a class of 30 never pays more than 2.4 $.
    "exam_grade":     {"label": "تصحيح المسابقات", "kind": "fixed", "price": None, "per": 1, "unit": "طالب", "need": "exams", "real": 0.022, "cap": 0.08},
    "timetable":      {"label": "جدول المدارس للحصص", "kind": "fixed", "price": 5.00, "per": 1, "unit": "جدول", "need": "timetable", "real": 0.05},
    "saved_lesson":   {"label": "درس محفوظ", "kind": "fixed", "price": None, "per": 1, "unit": "درس", "need": "lessons", "real": 0.05},
    "ready_exam":     {"label": "مسابقة جاهزة / دورة رسمية", "kind": "fixed", "price": None, "per": 1, "unit": "مسابقة", "need": "lessons", "real": 0.05},
    "question_model": {"label": "نموذج أسئلة", "kind": "fixed", "price": None, "per": 1, "unit": "نموذج", "need": "lessons", "real": 0.025},
    # «🖼️ بطاقة الدرس» (22/12): an illustrated summary poster; made once per lesson and then shown free to everyone
    "lesson_video":   {"label": "فيديو شرح الدرس مع نبيل", "kind": "fixed", "price": None, "per": 1, "unit": "فيديو", "need": "lessons", "real": 0.05, "cap": 1.0, "hold": 1.0},
    "lesson_card":    {"label": "بطاقة درس مصوّرة", "kind": "fixed", "price": None, "per": 1, "unit": "بطاقة", "need": "lessons", "real": 0.15, "cap": 0.6, "hold": 0.6},
    # the games hall (22/12): a round costs 2 cents, whatever the game; no AI runs, so «real» is almost nothing
    "game_round":     {"label": "جولة بصالة الألعاب", "kind": "fixed", "price": 0.02, "per": 1, "unit": "جولة", "need": "lessons", "real": 0.001},
    "live":           {"label": "محادثة Live مع نبيل", "kind": "fixed", "price": None, "per": 1, "unit": "جلسة (حتى 10 دقايق)", "need": "live", "real": 0.37},
    "ask":            {"label": "شرح أو سؤال", "kind": "metered", "rate": "text", "max": 0.06, "need": "ask"},
    "read":           {"label": "قراءة صورة أو ملف", "kind": "metered", "rate": "text", "max": 0.15, "need": "ask"},
    "voice":          {"label": "صوت نبيل", "kind": "metered", "rate": "voice", "max": 0.30, "need": "voice"},
    "images":         {"label": "صورة توضيحية", "kind": "metered", "rate": "image", "max": 0.20, "need": "images"},
    # «📁 شغلك جاهز» (Ustaz Nabil 25/12): his own multiplier per job, not the ×2 — simple files ×3, research / questionnaires /
    # photos ×4. `real` is an estimate until measured; the measured OpenRouter cost × mult is what is taken.
    "job_file":       {"label": "ملف Word / Excel / PDF", "kind": "fixed", "price": None, "per": 1, "unit": "ملف", "need": "prep", "real": 0.10, "cap": 2.0, "hold": 2.0, "mult": 3.0},
    "job_heavy":      {"label": "بحث أو استبيان", "kind": "fixed", "price": None, "per": 1, "unit": "شغلة", "need": "prep", "real": 0.45, "cap": 6.0, "hold": 6.0, "mult": 4.0},
    "job_photo":      {"label": "تلوين أو تصليح صورة", "kind": "fixed", "price": None, "per": 1, "unit": "صورة", "need": "prep", "real": 0.06, "cap": 0.8, "hold": 0.8, "mult": 4.0},
}


def _mult(p: Dict[str, Any], rates: Dict[str, float]) -> float:
    """A job's own multiplier (×3 / ×4) when it has one, else the platform's ×2."""
    return float(p.get("mult") or rates["multiplier"])
# Paid market rates (USD), only for calls that report no cost of their own. Text: gemini-3.5-flash-lite per 1M tokens.
# Voice: Gemini 3.8 Flash TTS from 1 Jan 2027, 18 $/1M audio tokens × 25 tokens/s = 0.027 $ a minute.
# Image: gemini-nano-banana-3 2K, 0.0504 $ an image. Tokens are estimated from characters when the provider gives none.
DEFAULT_RATES: Dict[str, float] = {"text_in": 0.30, "text_out": 2.50, "chars_per_token": 3.0, "voice_per_min": 0.027,
                                   "voice_chars_per_sec": 13.0, "image": 0.0504, "typical_in_chars": 3000, "typical_out_chars": 2400,
                                   "multiplier": 2.0}
CEILING = 1.5                 # what is reserved for a cost-based service = 1.5 × its usual price
DUST = 0.01                   # the safety floor: at or under one cent the balance is finished, the card shows, nothing runs
BIG = 0.10                    # a service that may take this share of what is left is confirmed first (in %, never in money)
MEASURED = "m:"               # provider prefix of operations whose real cost was measured, not assumed
PRICES_KEY = "prices_x2"      # prices saved under the ×2 rule (the older «prices» row stays in the database, unused)
HOLD_MINUTES = {"exam_grade": 180, "timetable": 60, "powerpoint": 40, "powerpoint_pics": 40}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(d: Optional[datetime]) -> Optional[datetime]:
    return d.replace(tzinfo=timezone.utc) if d is not None and d.tzinfo is None else d


def enabled() -> bool:
    """Off until Ustaz Nabil switches it on (NABIL_WALLET=on): deploying this changes nothing by itself."""
    return os.getenv("NABIL_WALLET", "off").strip().lower() in ("on", "1", "true", "yes")


def _engine():
    engine = osk._engine()
    _meta.create_all(engine, tables=[ops, settings])
    return engine


# ---------------- prices ----------------
def config() -> Dict[str, Any]:
    prices, rates = copy.deepcopy(DEFAULT_PRICES), dict(DEFAULT_RATES)
    with _engine().connect() as c:
        for k, v in c.execute(select(settings.c.key, settings.c.value)).fetchall():
            try:
                saved = json.loads(v)
            except Exception:
                continue
            if k == "rates":
                rates.update({x: float(y) for x, y in saved.items() if x in rates})
            elif k == PRICES_KEY:
                for s, p in saved.items():
                    if s in prices:
                        prices[s].update({x: y for x, y in p.items() if x in ("price", "per", "max", "real", "label", "unit", "cap")})
        for s, p in prices.items():                             # the last real gradings/exams say what one really costs
            if p["kind"] == "fixed" and p["price"] is None:
                rs = c.execute(select(ops.c.real_cost_usd, ops.c.units).where(ops.c.service == s, ops.c.status == "charged",
                               ops.c.provider.like(MEASURED + "%"), ops.c.real_cost_usd > 0).order_by(ops.c.id.desc()).limit(20)).fetchall()
                if len(rs) >= 3:
                    p["real"] = round(sum(r[0] for r in rs) / max(sum(_packs(p, r[1]) for r in rs), 1), 6)
                p["measured"] = len(rs)
    return {"prices": prices, "rates": rates}


def _packs(p: Dict[str, Any], units: float) -> int:
    return math.ceil(max(units, 1) / max(int(p.get("per") or 1), 1) - 1e-9)


def expected(p: Dict[str, Any], units: float, rates: Dict[str, float]) -> float:
    """The usual price of a fixed service: the one set by hand, else multiplier × its real cost."""
    one = _mult(p, rates) * float(p.get("real") or 0)
    one = float(p["price"]) if p.get("price") is not None else min(one, float(p.get("cap") or one))
    return round(_packs(p, units) * one, 6)


def metered_price(rate: str, rates: Dict[str, float], in_chars: float = 0, out_chars: float = 0, units: float = 1) -> float:
    if rate == "voice":
        return out_chars / max(rates["voice_chars_per_sec"], 1) / 60 * rates["voice_per_min"]
    if rate == "image":
        return units * rates["image"]
    cpt = max(rates["chars_per_token"], 0.5)
    return (in_chars / cpt) * rates["text_in"] / 1e6 + (out_chars / cpt) * rates["text_out"] / 1e6


def quote(service: str, units: float = 1, cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    cfg = cfg or config()
    p = cfg["prices"].get(service)
    if not p:
        raise HTTPException(status_code=400, detail="خدمة مش معروفة.")
    if p["kind"] == "fixed":
        price = expected(p, units, cfg["rates"])
        hold = price if p.get("price") is not None else round(price * CEILING, 6)
        if p.get("hold") and p.get("price") is None:
            hold = max(hold, _packs(p, units) * float(p["hold"]))          # a long job: its ceiling is reserved, not 1.5 × the usual
        if p.get("cap") and p.get("price") is None:
            hold = round(min(hold, _packs(p, units) * float(p["cap"])), 6)
        return {"service": service, "label": p["label"], "kind": "fixed", "price": price, "hold": hold, "units": units}
    typical = metered_price(p["rate"], cfg["rates"], cfg["rates"]["typical_in_chars"], cfg["rates"]["typical_out_chars"], units) * cfg["rates"]["multiplier"]
    cap = float(p["max"]) * max(units, 1)
    hold = round(cap if p["rate"] == "image" else min(cap, max(typical * 3, 0.0005)), 6)
    return {"service": service, "label": p["label"], "kind": "metered", "rate": p["rate"], "price": round(min(typical, cap), 6), "hold": hold, "units": units}


def price_table(cfg: Optional[Dict[str, Any]] = None) -> list:
    """Each service: its real cost (paid route), its price, the margin. For the admin page and the report."""
    cfg = cfg or config()
    out, r, mult = [], cfg["rates"], cfg["rates"]["multiplier"]
    for s, p in cfg["prices"].items():
        if p["kind"] == "fixed":
            price, real = expected(p, 1, r), float(p.get("real") or 0)
            per = f"لكل {p['per']} {p['unit']}" if p.get("per", 1) > 1 else f"لكل {p['unit']}"
            rule = "سعر محدّد باليد" if p.get("price") is not None else f"الكلفة × {mult:g}" + (f" (مقيسة على {p['measured']} عمليات)" if p.get("measured", 0) >= 3 else " (تقدير)")
        else:
            real = metered_price(p["rate"], r, r["typical_in_chars"] if p["rate"] == "text" else 0, r["typical_out_chars"])
            price, per, rule = real * mult, f"طلب عادي (كلفته × {mult:g})", f"الكلفة × {mult:g}"
        out.append({"service": s, "label": p["label"], "kind": p["kind"], "per": per, "rule": rule, "manual": p.get("price") is not None,
                    "price": round(price, 4), "real_paid": round(real, 4), "real_free_gemini": 0.0, "margin_paid": round(price - real, 4),
                    "margin_pct_paid": round(100 * (price - real) / price, 1) if price else 0.0})
    return out


# ---------------- balance ----------------
def totals(row, conn=None) -> Dict[str, Any]:
    """The one ledger of a code: OpenRouter's usage on its own key + the platform's charges + what is reserved now."""
    own = conn is None
    conn = conn or _engine().connect()
    try:
        rs = conn.execute(select(ops.c.status, ops.c.platform_usd, ops.c.key_cost_usd, ops.c.held_usd, ops.c.expires_at, ops.c.settled_at).where(ops.c.code_id == row.id)).fetchall()
    finally:
        if own:
            conn.close()
    now = _now()
    platform = sum((r.platform_usd or 0.0) for r in rs if r.status in ("charged", "refunded"))
    held = sum(r.held_usd for r in rs if r.status == "held" and (_aware(r.expires_at) or now) > now)
    # OpenRouter's number is a snapshot: the calls settled after it are added from their own known cost, so the balance moves at
    # once; and it is never less than all the calls we know of (their counter may lag a few seconds).
    done, at = [r for r in rs if r.status in ("charged", "refunded")], _aware(row.checked_at)
    since = sum((r.key_cost_usd or 0.0) for r in done if at is None or (_aware(r.settled_at) or now) > at)
    key_usage = max(float(row.spent_usd or 0.0) + since, sum((r.key_cost_usd or 0.0) for r in done))
    spent = key_usage + platform
    limit = float(row.limit_usd or 0.0)
    left = max(0.0, limit - spent)
    return {"limit_usd": limit, "openrouter_usd": round(key_usage, 6), "platform_usd": round(platform, 6), "spent_usd": round(spent, 6),
            "held_usd": round(held, 6), "left_usd": round(left, 6), "available_usd": round(max(0.0, left - held), 6),
            "percent_left": 0 if not limit or left <= DUST else max(0.1, min(100.0, math.ceil(1000 * left / limit) / 10))}


def _session_row(request: Request, session: str = ""):
    s = session or request.headers.get("x-nabil-code-session", "")
    if not s:
        raise HTTPException(status_code=402, detail={"wallet": "none", "message": "فعّل كود اشتراكك أول. اطلب الكود من الأستاذ نبيل — 70114995", "phone": "70114995"})
    _engine()
    r = osk.row_by_session(s)
    if not r:
        raise HTTPException(status_code=402, detail={"wallet": "none", "message": "الكود مش مفعّل على هالجهاز. اطلب كود من الأستاذ نبيل — 70114995", "phone": "70114995"})
    if r.status == "revoked":
        raise HTTPException(status_code=402, detail={"wallet": "revoked", "message": "هالكود موقوف. " + NEW_CODE, "phone": "70114995"})
    return r


# ---------------- hold / settle ----------------
class Hold:
    def __init__(self, code_id: int, op_id: str, service: str, held: float, already: bool = False):
        self.code_id, self.op_id, self.service, self.held, self.already = code_id, op_id, service, held, already


async def hold(row, service: str, units: float, op_id: str, approved: bool) -> Hold:
    cfg = config()
    q = quote(service, units, cfg)
    need = cfg["prices"][service]["need"]
    if need not in osk.PACKAGES[row.package]["services"]:
        raise HTTPException(status_code=403, detail={"wallet": "package", "message": f"هالخدمة مش ضمن باقة {osk.PACKAGES[row.package]['label']}."})
    op_id = (op_id or secrets.token_hex(12))[:120]
    await osk.refresh_before(row)                               # the balance as OpenRouter has it now, before every request
    engine = _engine()
    async with _lock:                                           # one reservation at a time: two tabs cannot overspend
        with engine.begin() as c:
            old = c.execute(select(ops).where(ops.c.code_id == row.id, ops.c.op_id == op_id)).first()
            if old is not None and old.status == "charged":
                return Hold(row.id, op_id, service, 0.0, already=True)   # same operation again: never charged twice
            if old is not None and old.status == "held" and (_aware(old.expires_at) or _now()) > _now():
                return Hold(row.id, op_id, service, old.held_usd)
            fresh = c.execute(select(osk._codes).where(osk._codes.c.id == row.id)).first()
            t = totals(fresh, c)
            exhausted = fresh.status == "exhausted" or t["left_usd"] <= DUST
            if not exhausted and q.get("rate") == "text" and DUST < t["available_usd"] < q["hold"]:
                q["hold"] = t["available_usd"]                  # the last question: answered with what is left, then the balance is 0
            if exhausted or t["available_usd"] + 1e-9 < q["hold"]:
                msg = NEW_CODE if exhausted else "رصيدك المتبقي لا يكفي لتنفيذ هذه الخدمة. اختر خدمة أقل كلفة أو جدّد اشتراكك."
                raise HTTPException(status_code=402, detail={"wallet": "empty" if exhausted else "insufficient", "message": msg, "phone": "70114995", "percent_left": t["percent_left"]})
            # Ustaz Nabil's rule (20/12): the student sees one thing, «الباقي من رصيدك» going down from 100 %. The charge is silent;
            # only a service that may take a tenth or more of what is left says so first, as a share of the balance.
            if not approved and q["kind"] == "fixed" and q["hold"] >= BIG * t["available_usd"]:
                share = lambda x: max(1, math.ceil(100 * x / max(t["limit_usd"], 1e-9)))
                lo, hi = share(q["price"]), share(q["hold"])
                text = f"{q['label']}: بياخد حوالي {lo}٪ من رصيدك" + ((f"، وما بيتخطّى {hi}٪" if cfg["prices"][service].get("cap") else " (حسب طول الشغل)") if hi > lo else "") + f". الباقي معك هلّق {t['percent_left']:g}٪."
                raise HTTPException(status_code=409, detail={"need_approval": True, "op": op_id, "percent_left": t["percent_left"],
                                                             "quote": {"service": service, "label": q["label"], "kind": "fixed",
                                                                       "text": text}})
            exp = _now() + timedelta(minutes=HOLD_MINUTES.get(service, 20))
            if old is not None:
                c.execute(update(ops).where(ops.c.id == old.id).values(status="held", held_usd=q["hold"], units=units, expires_at=exp, service=service))
            else:
                c.execute(insert(ops).values(code_id=row.id, op_id=op_id, service=service, units=units, held_usd=q["hold"],
                                             status="held", expires_at=exp, created_at=_now()))
    return Hold(row.id, op_id, service, q["hold"])


async def settle(h: Hold, ok: bool, *, units: Optional[float] = None, in_chars: float = 0, out_chars: float = 0,
                 real_cost: Optional[float] = None, key_cost: float = 0.0, provider: str = "", model: str = "") -> Dict[str, Any]:
    """Success → multiplier × the real cost, once. Failure → only what OpenRouter really took, without any profit.
    real_cost: the whole measured cost (None = not measured: estimated from the text at the market price);
    key_cost: the part of it already spent on the code's own OpenRouter key."""
    if h is None or h.already:
        return {"charged": 0.0, "already": bool(h and h.already)}
    cfg = config()
    p = cfg["prices"][h.service]
    mult = _mult(p, cfg["rates"])
    key_cost = max(0.0, float(key_cost or 0))
    measured = real_cost is not None and real_cost > 0
    async with _lock:
        with _engine().begin() as c:
            r = c.execute(select(ops).where(ops.c.code_id == h.code_id, ops.c.op_id == h.op_id)).first()
            if r is None or r.status != "held":
                return {"charged": 0.0, "already": bool(r is not None and r.status == "charged")}
            tag = (MEASURED if measured else "") + provider
            if not ok or (units is not None and units <= 0):
                c.execute(update(ops).where(ops.c.id == r.id).values(
                    status="refunded" if key_cost else "released", settled_at=_now(), provider=tag[:40], model=model[:80],
                    price_usd=round(key_cost, 6), real_cost_usd=round(key_cost, 6), key_cost_usd=round(key_cost, 6), platform_usd=0.0))
                row = c.execute(select(osk._codes).where(osk._codes.c.id == h.code_id)).first()
                if row is not None and row.status == "active" and totals(row, c)["left_usd"] <= DUST:
                    c.execute(update(osk._codes).where(osk._codes.c.id == row.id).values(status="exhausted"))
                return {"charged": round(key_cost, 6), "released": True}
            n = r.units if units is None else units
            if p["kind"] == "fixed":
                usual = expected(p, n, cfg["rates"])
                real = float(real_cost) if measured else float(p.get("real") or 0) * _packs(p, n)
                price = usual if p.get("price") is not None or not measured else mult * real
                if p.get("price") is None:                      # exactly 2 × the cost, up to what is really left
                    row = c.execute(select(osk._codes).where(osk._codes.c.id == h.code_id)).first()
                    price = min(price, r.held_usd + totals(row, c)["available_usd"])
                else:
                    price = min(price, r.held_usd)
                if p.get("cap") and p.get("price") is None:
                    price = max(min(price, _packs(p, n) * float(p["cap"])), real if measured else 0.0)
            else:
                real = float(real_cost) if measured else metered_price(p["rate"], cfg["rates"], in_chars, out_chars, n)
                row = c.execute(select(osk._codes).where(osk._codes.c.id == h.code_id)).first()
                price = min(mult * real, r.held_usd + totals(row, c)["available_usd"])     # never more than what is left
            price = round(price, 6)
            c.execute(update(ops).where(ops.c.id == r.id).values(
                status="charged", price_usd=price, real_cost_usd=round(real, 6), key_cost_usd=round(key_cost, 6),
                platform_usd=round(price - key_cost, 6), units=n, provider=tag[:40], model=model[:80], settled_at=_now()))
            row = c.execute(select(osk._codes).where(osk._codes.c.id == h.code_id)).first()
            t = totals(row, c)
            if t["left_usd"] <= DUST and row.status == "active":
                c.execute(update(osk._codes).where(osk._codes.c.id == row.id).values(status="exhausted"))
    return {"charged": price, **t}


async def settle_meter(h: Optional[Hold], ok: bool, meter, *, units: Optional[float] = None, in_chars: float = 0, out_chars: float = 0,
                       provider: str = "") -> Dict[str, Any]:
    """Settle with what the request's AI calls really cost (ai_meter); no AI call at all → the estimate from the text."""
    used = bool(meter and meter.calls)
    out = await settle(h, ok and not (meter and meter.failed), units=units, in_chars=in_chars, out_chars=out_chars,
                        real_cost=meter.total_usd if used else None, key_cost=meter.key_usd if used else 0.0,
                        provider=meter.providers() if used else provider, model=meter.models() if used else "")
    if used and meter.pending and h is not None and not h.already:
        t = asyncio.get_running_loop().create_task(_exact(h, list(meter.pending)))
        _TASKS.add(t); t.add_done_callback(_TASKS.discard)
    return out


_TASKS: set = set()


async def _generation_cost(key: str, gen: str) -> Optional[float]:
    import httpx
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.get(osk.BASE + "/generation", params={"id": gen}, headers={"Authorization": f"Bearer {key}"})
    v = (r.json().get("data") or {}).get("total_cost") if r.status_code == 200 else None
    return None if v is None else float(v)


async def _exact(h: Hold, pending: list, waits=(4, 10, 25)) -> float:
    """The exact cost of calls that were charged from an estimate: the difference × 2 goes to the same operation."""
    diff = 0.0
    for x in pending:
        for w in waits:
            await asyncio.sleep(w)
            try:
                cost = await _generation_cost(x["key"], x["gen"])
            except Exception:
                cost = None
            if cost is not None:
                diff += cost - x["usd"]
                break
    if abs(diff) < 1e-7:
        return 0.0
    cfg = config()
    mult = _mult(cfg["prices"].get(h.service) or {}, cfg["rates"])
    async with _lock:
        with _engine().begin() as c:
            r = c.execute(select(ops).where(ops.c.code_id == h.code_id, ops.c.op_id == h.op_id)).first()
            if r is None or r.status not in ("charged", "refunded"):
                return 0.0
            key = max(0.0, (r.key_cost_usd or 0.0) + diff)
            if r.status == "refunded":
                c.execute(update(ops).where(ops.c.id == r.id).values(price_usd=round(key, 6), real_cost_usd=round(key, 6), key_cost_usd=round(key, 6), platform_usd=0.0))
                return 0.0
            row = c.execute(select(osk._codes).where(osk._codes.c.id == h.code_id)).first()
            price = max(0.0, min((r.price_usd or 0.0) + mult * diff, (r.price_usd or 0.0) + totals(row, c)["available_usd"]))
            c.execute(update(ops).where(ops.c.id == r.id).values(price_usd=round(price, 6), real_cost_usd=round(max(0.0, (r.real_cost_usd or 0.0) + diff), 6),
                                                                 key_cost_usd=round(key, 6), platform_usd=round(price - key, 6)))
    return diff


# ---------------- in-process helper for this service's own endpoints ----------------
def bypass(request: Request) -> bool:
    """Ustaz Nabil himself (admin token) and his class device are not billed; the wallet may be switched off."""
    if not enabled():
        return True
    a = request.headers.get("x-nabil-admin", "")
    if a and auth_routes.ADMIN_TOKEN and hmac.compare_digest(a, auth_routes.ADMIN_TOKEN):
        return True
    return False


async def begin(request: Request, service: str, units: float = 1) -> Optional[Hold]:
    if bypass(request):
        return None
    row = _session_row(request)
    return await hold(row, service, units, request.headers.get("x-nabil-op", ""), request.headers.get("x-nabil-approve", "") == "1")


# ---------------- HTTP: public, students, the platform server, admin ----------------
_files_meta = MetaData()


def _server(request: Request) -> None:
    """hold/settle are called by the platform's own server only (shared secret), never by a browser."""
    want = os.getenv("NABIL_WALLET_SECRET", "")
    got = request.headers.get("x-nabil-wallet-secret", "")
    if not want or not hmac.compare_digest(got, want):
        raise HTTPException(status_code=403, detail="غير مخوّل.")


# What Nabil prepared once (explanations of official sessions, lessons): small text files the platform server keeps here, because its own
# disk is wiped at every restart. Server to server only; nothing about any student is in them.
_files = Table("nabil_platform_files", _files_meta, Column("path", String(200), primary_key=True), Column("sha", String(64), nullable=False),
               Column("content", Text, nullable=False), Column("updated_at", DateTime(timezone=True), nullable=False))


@router.post("/api/internal/files")
async def platform_files(request: Request):
    _server(request)
    d = await request.json()
    path, op = str(d.get("path") or ""), d.get("op")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9/_.-]{1,190}", path) or ".." in path:
        raise HTTPException(status_code=400, detail="path")
    e = _engine()
    _files_meta.create_all(e)
    with e.begin() as c:
        if op == "list":
            return {"paths": [r.path for r in c.execute(select(_files.c.path).where(_files.c.path.like(path.replace("_", r"\_") + "%", escape="\\")).order_by(_files.c.path).limit(20000))]}
        if op == "get":
            r = c.execute(select(_files).where(_files.c.path == path)).first()
            if r is None:
                raise HTTPException(status_code=404, detail="Not Found")
            return {"content": r.content, "sha": r.sha}
        if op == "put":
            text = str(d.get("content") or "")
            if not text or len(text) > 6_000_000:
                raise HTTPException(status_code=413, detail="size")
            v = {"sha": hashlib.sha256(text.encode()).hexdigest(), "content": text, "updated_at": _now()}
            if not c.execute(update(_files).where(_files.c.path == path).values(**v)).rowcount:
                c.execute(insert(_files).values(path=path, **v))
            return {"sha": v["sha"]}
    raise HTTPException(status_code=400, detail="op")


@router.get("/api/wallet/prices")
async def public_prices():
    cfg = config()
    return {"enabled": enabled(), "services": {s: {"label": p["label"], "kind": p["kind"]} for s, p in cfg["prices"].items()}}


@router.get("/api/wallet/balance")
async def balance(request: Request):
    row = _session_row(request)
    await osk._refresh(row)                                     # OpenRouter's own usage on the key, fresh
    with _engine().connect() as c:
        row = c.execute(select(osk._codes).where(osk._codes.c.id == row.id)).first()
        recent = c.execute(select(ops.c.service, ops.c.settled_at).where(ops.c.code_id == row.id, ops.c.status == "charged")
                           .order_by(ops.c.id.desc()).limit(20)).fetchall()
    labels = config()["prices"]
    t = totals(row)
    # Ustaz Nabil 25/12 (supersedes the % only rule of 20/12): the student sees what is left in dollars, of what he paid
    return {"percent_left": t["percent_left"], "left_usd": round(max(0.0, float(t["left_usd"])), 2), "status": row.status, "package": row.package, "stations": osk.STATIONS,
            "recent": [{"service": labels.get(r.service, {}).get("label", r.service), "at": r.settled_at.isoformat() if r.settled_at else None} for r in recent]}


class HoldRequest(BaseModel):
    session: str = Field(min_length=10, max_length=200)
    service: str = Field(min_length=2, max_length=32)
    units: float = Field(default=1, gt=0, le=10000)
    op: str = Field(default="", max_length=120)
    approved: bool = False


class SettleRequest(BaseModel):
    session: str = Field(min_length=10, max_length=200)
    op: str = Field(min_length=1, max_length=120)
    service: str = Field(min_length=2, max_length=32)
    ok: bool
    units: Optional[float] = Field(default=None, ge=0, le=10000)
    in_chars: float = Field(default=0, ge=0)
    out_chars: float = Field(default=0, ge=0)
    real_cost: Optional[float] = Field(default=None, ge=0, le=100)
    key_cost: float = Field(default=0, ge=0, le=100)
    provider: str = Field(default="", max_length=40)
    model: str = Field(default="", max_length=80)


@router.post("/api/wallet/hold")
async def http_hold(payload: HoldRequest, request: Request):
    _server(request)
    if not enabled():
        return {"op": payload.op, "billing": "off"}
    row = _session_row(request, payload.session)
    h = await hold(row, payload.service, payload.units, payload.op, payload.approved)
    return {"op": h.op_id, "held": h.held, "already": h.already}


@router.post("/api/wallet/settle")
async def http_settle(payload: SettleRequest, request: Request):
    _server(request)
    if not enabled():
        return {"billing": "off"}
    row = _session_row(request, payload.session)
    with _engine().connect() as c:
        r = c.execute(select(ops).where(ops.c.code_id == row.id, ops.c.op_id == payload.op)).first()
    if r is None:
        raise HTTPException(status_code=404, detail="ما في هالعملية.")
    return await settle(Hold(row.id, payload.op, r.service, r.held_usd), payload.ok, units=payload.units, in_chars=payload.in_chars,
                        out_chars=payload.out_chars, real_cost=payload.real_cost, key_cost=payload.key_cost, provider=payload.provider, model=payload.model)


@router.get("/api/admin/wallet/prices")
async def admin_prices(request: Request):
    auth_routes.require_admin(request)
    cfg = config()
    return {**cfg, "table": price_table(cfg), "enabled": enabled()}


class PricesUpdate(BaseModel):
    prices: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    rates: Dict[str, float] = Field(default_factory=dict)


@router.put("/api/admin/wallet/prices")
async def admin_set_prices(payload: PricesUpdate, request: Request):
    auth_routes.require_admin(request)
    cur = config()
    for s, p in payload.prices.items():
        if s not in cur["prices"]:
            raise HTTPException(status_code=400, detail=f"خدمة مش معروفة: {s}")
        for k in ("price", "max", "real", "cap"):
            if k == "price" and p.get(k, 0) is None:            # empty price = back to multiplier × the real cost
                continue
            if k in p and not (0 <= float(p[k]) <= 1000):
                raise HTTPException(status_code=400, detail=f"رقم غلط: {s}.{k}")
        if "per" in p and not (1 <= int(p["per"]) <= 100):
            raise HTTPException(status_code=400, detail=f"رقم غلط: {s}.per")
    for k, v in payload.rates.items():
        if k not in cur["rates"] or not (0 <= float(v) <= 100000):
            raise HTTPException(status_code=400, detail=f"سعر سوق غلط: {k}")
    if not (1 <= float(payload.rates.get("multiplier", 2)) <= 100):
        raise HTTPException(status_code=400, detail="مضاعف السعر لازم يكون من 1 لـ100.")
    with _engine().begin() as c:
        saved = {k: json.loads(v) for k, v in c.execute(select(settings.c.key, settings.c.value)).fetchall()}
        merged_p = saved.get(PRICES_KEY, {})
        for s, p in payload.prices.items():
            merged_p.setdefault(s, {}).update({k: (None if v is None else int(v) if k == "per" else (float(v) if k in ("price", "max", "real", "cap") else str(v)[:80]))
                                               for k, v in p.items() if k in ("price", "per", "max", "real", "label", "unit", "cap")})
        merged_r = {**saved.get("rates", {}), **{k: float(v) for k, v in payload.rates.items()}}
        for key, val in ((PRICES_KEY, merged_p), ("rates", merged_r)):
            if c.execute(select(settings.c.key).where(settings.c.key == key)).first():
                c.execute(update(settings).where(settings.c.key == key).values(value=json.dumps(val, ensure_ascii=False)))
            else:
                c.execute(insert(settings).values(key=key, value=json.dumps(val, ensure_ascii=False)))
    cfg = config()
    return {**cfg, "table": price_table(cfg)}


@router.get("/api/admin/wallet/by-session")
async def admin_by_session(request: Request):
    """For Ustaz Nabil (and the tests): the full ledger in dollars of the code behind a session."""
    auth_routes.require_admin(request)
    row = _session_row(request)
    return {**totals(row), "status": row.status, "id": row.id}


@router.get("/api/admin/wallet/report")
async def admin_report(request: Request):
    """Per code: allowance, OpenRouter, platform, left. Per service: how many, revenue, real cost, margin."""
    auth_routes.require_admin(request)
    cfg = config()
    with _engine().connect() as c:
        codes = c.execute(select(osk._codes).where(osk._codes.c.status.in_(("new", "active", "exhausted", "revoked"))).order_by(osk._codes.c.id.desc())).fetchall()
        rows = c.execute(select(ops).where(ops.c.status == "charged")).fetchall()
        seen: Dict[int, list] = {}
        for x in c.execute(select(ops.c.code_id, ops.c.key_cost_usd).where(ops.c.status.in_(("charged", "refunded")))).fetchall():
            seen.setdefault(x.code_id, []).append(x.key_cost_usd or 0.0)
        paid: Dict[int, list] = {}
        for x in rows:                                          # services that really cost something: their price ÷ their cost must be 2
            if (x.real_cost_usd or 0) > 0 and str(x.provider or "").startswith(MEASURED):
                a = paid.setdefault(x.code_id, [0.0, 0.0]); a[0] += x.price_usd or 0.0; a[1] += x.real_cost_usd
        per_code = [{"id": r.id, "package": r.package, "status": r.status, "student_name": r.student_name or "", **totals(r, c),
                     "openrouter_counter_usd": round(float(r.spent_usd or 0), 6), "recorded_usd": round(sum(seen.get(r.id, [])), 6),
                     "ratio": round(paid[r.id][0] / paid[r.id][1], 3) if paid.get(r.id) and paid[r.id][1] else None} for r in codes]
    services: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        s = services.setdefault(r.service, {"label": cfg["prices"].get(r.service, {}).get("label", r.service), "count": 0, "revenue": 0.0, "real_cost": 0.0})
        s["count"] += 1
        s["revenue"] += r.price_usd or 0.0
        s["real_cost"] += r.real_cost_usd or 0.0
    for s in services.values():
        s["margin"] = round(s["revenue"] - s["real_cost"], 6)
        s["revenue"], s["real_cost"] = round(s["revenue"], 6), round(s["real_cost"], 6)
    return {"codes": per_code, "services": services, "table": price_table(cfg)}
