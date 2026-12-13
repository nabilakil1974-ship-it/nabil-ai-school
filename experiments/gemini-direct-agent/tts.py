"""Natural Arabic voice for Ustaz Nabil, free: Microsoft's neural voices through edge-tts (no key, no account, no card).

Lebanese voices exist: ar-LB-RamiNeural (man) and ar-LB-LaylaNeural (woman); ar-SA-HamedNeural is the voice the main
NABIL app already uses. Honest limits: edge-tts talks to the service that reads pages aloud in the Edge browser; it is free
and needs no key, but it is not an official paid API, so Microsoft could change or limit it. If it fails, the page falls
back to the phone's own voice by itself, so the lesson never stops. English and French keep the phone's voices (unchanged).
"""
from __future__ import annotations

import hashlib
from collections import OrderedDict
from typing import Optional

VOICES = {"rami": "ar-LB-RamiNeural", "layla": "ar-LB-LaylaNeural", "hamed": "ar-SA-HamedNeural", "zariyah": "ar-SA-ZariyahNeural"}
DEFAULT = "rami"
MAX_CHARS = 700
_cache: "OrderedDict[str, bytes]" = OrderedDict()
CACHE_ITEMS = 300


def voice_name(v: Optional[str]) -> str:
    return VOICES.get((v or DEFAULT).lower(), VOICES[DEFAULT])


async def synth(text: str, voice: Optional[str] = None, rate: str = "+0%", communicate=None) -> bytes:
    """MP3 bytes for one sentence or short paragraph. Same text and voice are served from memory."""
    text = " ".join(str(text or "").split())[:MAX_CHARS]
    if not text:
        raise ValueError("empty")
    name = voice_name(voice)
    key = hashlib.sha1(f"{name}|{rate}|{text}".encode()).hexdigest()
    if key in _cache:
        _cache.move_to_end(key)
        return _cache[key]
    if communicate is None:
        import edge_tts
        communicate = edge_tts.Communicate
    audio = bytearray()
    async for chunk in communicate(text, name, rate=rate).stream():
        if chunk.get("type") == "audio":
            audio += chunk["data"]
    if not audio:
        raise RuntimeError("no audio")
    _cache[key] = bytes(audio)
    while len(_cache) > CACHE_ITEMS:
        _cache.popitem(last=False)
    return _cache[key]
