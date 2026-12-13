"""Professional illustrations (paid image model) — ready but LOCKED.

Nothing is generated and nothing is spent unless NABIL_IMAGE_API=on is set by Ustaz Nabil after he approves the cost.
Per student and month: at most 100 images and 4 $. Before an image: the worst-case cost is reserved atomically
(conditional UPDATE, like the question quota); after it: settled with the real token cost; a failure gives everything
back. 2K is used only if, after it, the budget left still pays every remaining image of the 100 at 1K; otherwise 1K.
Prices (Gemini API pricing page, 13/12/2026), per image: gemini-nano-banana-3 1K 0.0336 $, 2K 0.0504 $;
gemini-3-pro-image (complex images, max 10/month) 0.134 $; input tokens 1.50 $/1M (≈0.0005 $ a request).
"""
from __future__ import annotations

import os
from typing import Any, Dict, Optional

from sqlalchemy import Column, Float, Integer, String, Table, insert, select, update
from sqlalchemy.exc import IntegrityError

import accounts

MONTHLY_IMAGES = int(os.getenv("NABIL_IMAGES_PER_MONTH", "100"))
MONTHLY_USD = min(float(os.getenv("NABIL_IMAGE_USD_PER_MONTH", "4")), 4.0)
PRO_PER_MONTH = 10
PRICE = {("gemini-nano-banana-3", "1K"): 0.0336, ("gemini-nano-banana-3", "2K"): 0.0504, ("gemini-3-pro-image", "2K"): 0.134}
INPUT_ALLOWANCE = 0.001   # prompt tokens, generous

image_month = Table(
    "image_month", accounts.metadata,
    Column("student_id", String(24), primary_key=True),
    Column("month", String(7), primary_key=True),
    Column("images", Integer, nullable=False, default=0),
    Column("pro_images", Integer, nullable=False, default=0),
    Column("reserved_usd", Float, nullable=False, default=0.0),
    Column("spent_usd", Float, nullable=False, default=0.0),
)


def enabled() -> bool:
    return os.getenv("NABIL_IMAGE_API", "off").strip().lower() == "on"


class ImageQuota:
    def __init__(self, store: accounts.Store):
        accounts.metadata.create_all(store.engine, tables=[image_month])
        self.store = store

    def _row(self, sid: str, month: str) -> None:
        with self.store.engine.begin() as c:
            if c.execute(select(image_month.c.month).where((image_month.c.student_id == sid) & (image_month.c.month == month))).first():
                return
            try:
                c.execute(insert(image_month).values(student_id=sid, month=month, images=0, pro_images=0, reserved_usd=0.0, spent_usd=0.0))
            except IntegrityError:
                pass

    def status(self, sid: str) -> Dict[str, Any]:
        month = accounts.this_month()
        self._row(sid, month)
        with self.store.engine.connect() as c:
            r = c.execute(select(image_month).where((image_month.c.student_id == sid) & (image_month.c.month == month))).mappings().one()
        return {"month": month, "images": r["images"], "images_left": max(0, MONTHLY_IMAGES - r["images"]), "pro_left": max(0, PRO_PER_MONTH - r["pro_images"]),
                "usd_left": round(max(0.0, MONTHLY_USD - r["spent_usd"] - r["reserved_usd"]), 4), "enabled": enabled()}

    def plan(self, sid: str, pro: bool = False) -> Optional[Dict[str, Any]]:
        """Which model/resolution this image gets, or None when the month's images or money are used up."""
        s = self.status(sid)
        if s["images_left"] <= 0:
            return None
        if pro and s["pro_left"] > 0:
            cost = PRICE[("gemini-3-pro-image", "2K")] + INPUT_ALLOWANCE
            if s["usd_left"] - cost >= (s["images_left"] - 1) * (PRICE[("gemini-nano-banana-3", "1K")] + INPUT_ALLOWANCE):
                return {"model": "gemini-3-pro-image", "size": "2K", "reserve": cost, "pro": True}
        two_k = PRICE[("gemini-nano-banana-3", "2K")] + INPUT_ALLOWANCE
        one_k = PRICE[("gemini-nano-banana-3", "1K")] + INPUT_ALLOWANCE
        if s["usd_left"] - two_k >= (s["images_left"] - 1) * one_k:
            return {"model": "gemini-nano-banana-3", "size": "2K", "reserve": two_k, "pro": False}
        if s["usd_left"] >= one_k:
            return {"model": "gemini-nano-banana-3", "size": "1K", "reserve": one_k, "pro": False}
        return None

    def reserve(self, sid: str, p: Dict[str, Any]) -> bool:
        month = accounts.this_month()
        self._row(sid, month)
        m = image_month.c
        cond = (m.student_id == sid) & (m.month == month) & (m.images < MONTHLY_IMAGES) & (m.spent_usd + m.reserved_usd + p["reserve"] <= MONTHLY_USD)
        if p.get("pro"):
            cond = cond & (m.pro_images < PRO_PER_MONTH)
        with self.store.engine.begin() as c:
            return bool(c.execute(update(image_month).where(cond).values(
                images=m.images + 1, pro_images=m.pro_images + (1 if p.get("pro") else 0), reserved_usd=m.reserved_usd + p["reserve"])).rowcount)

    def settle(self, sid: str, p: Dict[str, Any], real_usd: Optional[float]) -> None:
        """real_usd None = the image failed: the image and its money are given back."""
        month = accounts.this_month()
        m = image_month.c
        left = m.reserved_usd - p["reserve"]
        values = {"reserved_usd": accounts.case((left > 0, left), else_=0.0)}
        if real_usd is None:
            values.update(images=m.images - 1, pro_images=m.pro_images - (1 if p.get("pro") else 0))
        else:
            values["spent_usd"] = m.spent_usd + real_usd
        with self.store.engine.begin() as c:
            c.execute(update(image_month).where((m.student_id == sid) & (m.month == month)).values(**values))


async def illustrate(quota: ImageQuota, sid: str, prompt: str, pro: bool = False, provider=None) -> Dict[str, Any]:
    """The only door to the paid model. Locked unless NABIL_IMAGE_API=on; provider(prompt, model, size) -> (bytes, real_usd)."""
    if not enabled() or provider is None:
        return {"ok": False, "error": "locked", "message": "الصور التوضيحية الاحترافية مقفولة حالياً."}
    p = quota.plan(sid, pro)
    if not p or not quota.reserve(sid, p):
        return {"ok": False, "error": "quota", "message": "خلصت صور هالشهر.", **quota.status(sid)}
    try:
        data, real = await provider(prompt, p["model"], p["size"])
    except Exception:
        quota.settle(sid, p, None)
        return {"ok": False, "error": "failed", "message": "ما زبطت الصورة، وما انحسبت."}
    quota.settle(sid, p, real)
    return {"ok": True, "model": p["model"], "size": p["size"], "bytes": data, **quota.status(sid)}
