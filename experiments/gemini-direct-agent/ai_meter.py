"""What one request really cost, counted call by call.

The billing middleware opens a Meter for the request; every AI call made while serving it (chat, exam, grading, voice) reports
here. `key_usd` was spent on the code's own OpenRouter key (OpenRouter counts it there by itself); `free_usd` is what a call
served by the platform's Gemini key would have cost at the paid market price. The wallet charges multiplier × (key + free).
"""
from __future__ import annotations

import contextvars
from typing import Any, Dict, List, Optional, Tuple

# USD per 1M tokens (input, output). OpenRouter's own `usage.cost` is used whenever it is there; this table is for the calls
# that carry no cost (the platform's Gemini key) and for estimates. Checked 20 Dec 2026 on OpenRouter's public model pages.
RATES: Dict[str, Tuple[float, float]] = {
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "gemini-3.5-flash": (1.50, 9.00),
    "gemini-3.6-flash": (0.75, 3.75),
    "gemini-3.1-flash-lite": (0.25, 1.50),
    "gemini-4-carbon": (4.00, 20.00),           # doubled on 1 Dec 2026 (it was 2 / 10)
    "gemini-4-neon": (3.00, 15.00),
}


def rate_of(model: str) -> Tuple[float, float]:
    name = str(model or "").split("/")[-1].split(":")[0]
    if name in RATES:
        return RATES[name]
    return RATES["gemini-3.5-flash-lite"] if "lite" in name else RATES["gemini-3.5-flash"]


def market_usd(model: str, tin: float, tout: float) -> float:
    a, b = rate_of(model)
    return (float(tin or 0) * a + float(tout or 0) * b) / 1e6


class Meter:
    def __init__(self, parent: Optional["Meter"] = None) -> None:
        self.parent = parent                     # grading marks several copies at once: each has its own meter inside the class's
        self.calls: List[Dict[str, Any]] = []
        self.failed = False                      # the answer was an error although the HTTP status was 200 (streams)
        self.escalated = 0                       # grading: exercises sent on to the strong model
        self.exercises = 0
        self.left_to_teacher = 0                 # grading: open exercises not sent up because the budget was used
        self.budget: Optional[float] = None      # grading: what this whole class may cost at most (None = no limit)
        self.copies = self.done = 0
        self.pages: List[range] = []             # grading: the pages of each copy
        self.pending: List[Dict[str, Any]] = []  # calls billed from an estimate whose exact cost OpenRouter gives a few seconds later

    @property
    def key_usd(self) -> float:
        return sum(c["usd"] for c in self.calls if c["on_key"])

    @property
    def free_usd(self) -> float:
        return sum(c["usd"] for c in self.calls if not c["on_key"])

    @property
    def total_usd(self) -> float:
        return self.key_usd + self.free_usd

    def providers(self) -> str:
        return "+".join(sorted({"openrouter" if c["on_key"] else "gemini" for c in self.calls}))

    def models(self) -> str:
        return ",".join(dict.fromkeys(str(c["model"]).split("/")[-1] for c in self.calls))


METER: "contextvars.ContextVar[Optional[Meter]]" = contextvars.ContextVar("nabil_ai_meter", default=None)


def record(model: str, usage: Optional[Dict[str, Any]] = None, *, on_key: bool, tin: float = 0, tout: float = 0,
           usd: Optional[float] = None, gen: str = "", key: str = "") -> float:
    """One AI call. `usage` is OpenRouter's block (its `cost` wins); otherwise tokens at the market price."""
    u = usage or {}
    tin, tout = u.get("prompt_tokens") or tin, u.get("completion_tokens") or tout
    if usd is None:
        cost = u.get("cost")
        usd = float(cost) if cost is not None else market_usd(model, tin, tout)
    m = METER.get()
    while m is not None:
        m.calls.append({"model": model, "on_key": on_key, "in": int(tin or 0), "out": int(tout or 0), "usd": float(usd)})
        if gen and key and on_key:
            m.pending.append({"gen": gen, "key": key, "usd": float(usd)})
        m = m.parent
    return float(usd)
