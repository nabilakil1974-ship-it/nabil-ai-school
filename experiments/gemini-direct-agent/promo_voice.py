"""The promo films of the platform, read by Nabil's own Gemini voice on the FREE daily share, never on a paid key or a student's code.
One call per film; the sound is kept once in nabil_platform_files (promo/voice/<film>-<hash>.json) and fetched from there to be mixed."""
import asyncio, base64, hashlib, json, logging, os
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import insert, select

import accounts, lesson_audio, wallet

logger = logging.getLogger("nabil.promo")
FILMS = json.loads((Path(__file__).parent / "promo_voice.json").read_text(encoding="utf-8"))


def path_of(film: str) -> str:
    return f"promo/voice/{film}-" + hashlib.sha256("\n".join(FILMS[film]).encode()).hexdigest()[:12] + ".json"


def _mp3(pcm: bytes) -> bytes:
    import lameenc
    e = lameenc.Encoder()
    e.set_bit_rate(128); e.set_in_sample_rate(lesson_audio.SAMPLE_RATE); e.set_channels(1); e.set_quality(2)
    return bytes(e.encode(pcm) + e.flush())


def missing() -> list:
    e = wallet._engine()
    wallet._files_meta.create_all(e)
    with e.connect() as c:
        have = {r.path for r in c.execute(select(wallet._files.c.path).where(wallet._files.c.path.like("promo/voice/%")))}
    return [f for f in FILMS if path_of(f) not in have]


async def make(api_key: str, synth=None) -> int:
    """The films still without a voice. Stops at the free limit; returns how many are left."""
    synth = synth or lesson_audio.gemini_pcm
    left = missing()
    for film in list(left):
        try:
            pcm = await asyncio.wait_for(synth(api_key, "\n\n".join(FILMS[film])), timeout=170)
        except Exception as exc:
            logger.warning("promo voice %s: %s %s", film, type(exc).__name__, str(exc)[:300])
            if lesson_audio._is_limit(exc) == "minute":
                await asyncio.sleep(45)
                continue
            break
        text = json.dumps({"film": film, "seconds": round(len(pcm) / 2 / lesson_audio.SAMPLE_RATE, 1), "mp3": base64.b64encode(_mp3(pcm)).decode()})
        with wallet._engine().begin() as c:
            c.execute(insert(wallet._files).values(path=path_of(film), sha=hashlib.sha256(text.encode()).hexdigest(), content=text, updated_at=datetime.now(timezone.utc)))
        left.remove(film)
        logger.info("promo voice %s ready", film)
        await asyncio.sleep(25)
    return len(left)


async def loop(api_key: str) -> None:
    if not os.getenv("RENDER") or not api_key or accounts.BILLING_MODE == "paid":
        return
    await asyncio.sleep(15)                                   # before the lessons take the day's free share
    while True:
        try:
            if not await make(api_key):
                return
        except Exception as exc:
            logger.warning("promo voice: %s", type(exc).__name__)
        await asyncio.sleep(1200)
