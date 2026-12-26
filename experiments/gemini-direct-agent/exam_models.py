"""Model exams written on the pattern of the Lebanese official sessions (CRDP), grade 9 and grade 12, maths / physics /
chemistry / biology, English and French. A new exam is given one of them as a model of LAYOUT and MARKING (how an exercise is
built, how its marks are split, how the scheme is written), never as content to copy."""
from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any, Dict, List, Optional

_DATA: Optional[List[Dict[str, Any]]] = None
SUBJ = {"math": "math", "mathematics": "math", "الرياضيات": "math", "physics": "phys", "الفيزياء": "phys",
        "chemistry": "chem", "الكيمياء": "chem", "biology": "bio", "علوم الحياة": "bio", "science": "phys", "العلوم": "phys"}


def _all() -> List[Dict[str, Any]]:
    global _DATA
    if _DATA is None:
        try:
            _DATA = json.loads((Path(__file__).parent / "data" / "exam_models.json").read_text(encoding="utf-8"))
        except Exception:
            _DATA = []
    return _DATA


def pick(subject: str, grade: int, language: str, seed: Any = None) -> Optional[Dict[str, Any]]:
    sub = SUBJ.get((subject or "").strip().lower()) or SUBJ.get((subject or "").strip())
    if not sub:
        return None
    level = 9 if grade <= 10 else 12
    lang = "fr" if language == "fr" else "en"
    pool = [m for m in _all() if m["sub"] == sub and m["grade"] == level and m["lang"] == lang] or \
           [m for m in _all() if m["sub"] == sub and m["grade"] == level]
    return random.Random(seed).choice(pool) if pool else None


def as_prompt(m: Dict[str, Any], limit: int = 7000) -> str:
    lines = [f"MODEL PAPER (official-exam pattern, {m['minutes']} min, /{m['total']}; {m.get('basis', '')}):"]
    for x in m["ex"]:
        lines.append(f"\n{x['t']}")
        lines += [str(p) for p in x.get("p") or []]
        for i in x["items"]:
            o = ("  options: " + " | ".join(map(str, i["o"]))) if i.get("o") else ""
            lines.append(f"  {i.get('n')}) [{i.get('m')} pt] {i.get('q')}{o}\n     scheme: {i.get('a')}")
    s = "\n".join(lines)
    return s[:limit]
