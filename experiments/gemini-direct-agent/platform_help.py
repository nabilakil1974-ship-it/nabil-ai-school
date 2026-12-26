"""The blue Nabil knows the platform's «تعليمات» page: asked about a button, he explains it with the very steps written there.
platform_help.json is written by the platform (node platform-help.js > platform_help.json); its test compares the two."""
import json
import re
from pathlib import Path
from typing import List

_D = json.loads((Path(__file__).parent / "platform_help.json").read_text(encoding="utf-8"))
_ABOUT = {k: re.compile(v) for k, v in _D["about"].items()}
_R = {k: re.compile(_D[k]) for k in ("how", "all", "lesson", "keep")}


def norm(t: str) -> str:
    t = re.sub(r"[\u064B-\u0652\u0640]", "", (t or "").lower())
    t = re.sub("[أإآ]", "ا", t).replace("ة", "ه").replace("ؤ", "و")
    return re.sub(r"\s+", " ", re.sub(r"[^\w ]|_", " ", re.sub("[ىئ]", "ي", t))).strip()


def find(q: str) -> List[dict]:
    t = norm(q)
    if not t or len(t) > 220 or not _R["how"].search(t) or (_R["lesson"].search(t) and not _R["keep"].search(t)):
        return []
    hit = [x for x in _D["items"] if x["id"] in _ABOUT and _ABOUT[x["id"]].search(t)][:3]
    return hit or ([{**x, "text": x["about"]} for x in _D["items"]] if _R["all"].search(t) else [])


def context_for(q: str) -> str:
    f = find(q)
    return "\n\n[" + _D["rule"] + "\n" + "\n".join(f"— {x['title']}:\n{x['text']}" for x in f) + "]" if f else ""
