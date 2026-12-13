"""DeepSeek: text-only backup when Gemini (the main teacher) refuses or fails.

Rules set by Ustaz Nabil (13/12/2026):
- used only after Gemini fails, never first; text only (no images, no voice, no tools);
- a hard monthly cap of 5 $ (NABIL_DEEPSEEK_CAP_USD may lower it, never raise it: raising needs a code change he approves);
- the worst-case cost of a call is reserved atomically BEFORE the call; when the cap would be passed the backup stops
  by itself until next month; after the call the real cost (from DeepSeek's own token counts) replaces the reservation.
Prices (api-docs.deepseek.com, 12/12/2026), deepseek-flash per 1M tokens, peak rates used to stay on the safe side:
input 0.30 $, output 1.20 $.
"""
from __future__ import annotations

import os
from typing import Dict, List, Optional, Tuple

import httpx
from sqlalchemy import Column, Float, Integer, String, Table, insert, select, update
from sqlalchemy.exc import IntegrityError

import accounts

HARD_MAX_USD = 5.0
def configured_cap() -> float:
    try:
        return max(0.0, min(float(os.getenv("NABIL_DEEPSEEK_CAP_USD", "5") or 0), HARD_MAX_USD))
    except ValueError:
        return 0.0


CAP_USD = configured_cap()
MODEL = "deepseek-flash"
PRICE_IN, PRICE_OUT = 0.30, 1.20          # $ per 1M tokens (peak, cache miss)
URL = "https://api.deepseek.com/chat/completions"

deepseek_month = Table(
    "deepseek_month", accounts.metadata,
    Column("month", String(7), primary_key=True),
    Column("calls", Integer, nullable=False, default=0),
    Column("reserved_usd", Float, nullable=False, default=0.0),
    Column("spent_usd", Float, nullable=False, default=0.0),
)


class BackupUnavailable(Exception):
    pass


def key() -> str:
    return os.getenv("DEEPSEEK_API_KEY", "").strip()


def enabled() -> bool:
    return bool(key()) and CAP_USD > 0


def cost(tin: int, tout: int) -> float:
    return (tin * PRICE_IN + tout * PRICE_OUT) / 1e6


class Budget:
    def __init__(self, store: accounts.Store):
        accounts.metadata.create_all(store.engine, tables=[deepseek_month])
        self.store = store

    def _row(self, month: str) -> None:
        with self.store.engine.begin() as c:
            if c.execute(select(deepseek_month.c.month).where(deepseek_month.c.month == month)).first():
                return
            try:
                c.execute(insert(deepseek_month).values(month=month, calls=0, reserved_usd=0.0, spent_usd=0.0))
            except IntegrityError:
                pass

    def status(self) -> Dict[str, float]:
        month = accounts.this_month()
        self._row(month)
        with self.store.engine.connect() as c:
            r = c.execute(select(deepseek_month).where(deepseek_month.c.month == month)).mappings().one()
        return {"month": month, "cap_usd": CAP_USD, "spent_usd": round(r["spent_usd"], 4), "calls": r["calls"],
                "remaining_usd": round(max(0.0, CAP_USD - r["spent_usd"] - r["reserved_usd"]), 4), "enabled": enabled()}

    def reserve(self, usd: float) -> bool:
        month = accounts.this_month()
        self._row(month)
        m = deepseek_month.c
        with self.store.engine.begin() as c:
            return bool(c.execute(update(deepseek_month).where(
                (m.month == month) & (m.spent_usd + m.reserved_usd + usd <= CAP_USD)).values(
                reserved_usd=m.reserved_usd + usd, calls=m.calls + 1)).rowcount)

    def settle(self, reserved: float, real: Optional[float]) -> None:
        month = accounts.this_month()
        m = deepseek_month.c
        left = m.reserved_usd - reserved
        values = {"reserved_usd": accounts.case((left > 0, left), else_=0.0)}
        if real is None:
            values["calls"] = m.calls - 1
        else:
            values["spent_usd"] = m.spent_usd + real
        with self.store.engine.begin() as c:
            c.execute(update(deepseek_month).where(m.month == month).values(**values))


async def complete(budget: Budget, system: str, messages: List[Dict[str, str]], max_tokens: int = 1400,
                   json_mode: bool = False, transport: Optional[httpx.AsyncBaseTransport] = None) -> Tuple[str, int, int]:
    """One text answer from DeepSeek within the monthly cap. Raises BackupUnavailable when off or when the cap is reached."""
    if not enabled():
        raise BackupUnavailable("off")
    chars = len(system) + sum(len(m["content"]) for m in messages)
    reserve = cost(chars + 200, max_tokens)                   # worst case: one token per character, the longest answer
    if not budget.reserve(reserve):
        raise BackupUnavailable("cap")
    body = {"model": MODEL, "messages": [{"role": "system", "content": system}] + messages,
            "max_tokens": max_tokens, "temperature": 0.4, "stream": False}
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    try:
        async with httpx.AsyncClient(timeout=120, transport=transport) as client:
            r = await client.post(URL, headers={"Authorization": "Bearer " + key()}, json=body)
            r.raise_for_status()
            data = r.json()
        text = data["choices"][0]["message"]["content"] or ""
        u = data.get("usage") or {}
        tin, tout = int(u.get("prompt_tokens") or chars // 2), int(u.get("completion_tokens") or len(text) // 2)
    except Exception:
        budget.settle(reserve, None)
        raise
    budget.settle(reserve, cost(tin, tout))
    return text, tin, tout
