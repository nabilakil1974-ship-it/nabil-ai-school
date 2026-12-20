import asyncio, importlib


def test_one_call_per_film_kept_once_and_stops_at_the_free_limit(monkeypatch, tmp_path):
    import wallet, promo_voice
    from sqlalchemy import create_engine
    e = create_engine(f"sqlite:///{tmp_path}/p.db")
    monkeypatch.setattr(wallet, "_engine", lambda: e)
    async def nosleep(_): return None
    monkeypatch.setattr(promo_voice.asyncio, "sleep", nosleep)
    calls = []
    async def synth(key, text):
        calls.append(key)
        if len(calls) == 3:
            raise RuntimeError("429 RESOURCE_EXHAUSTED per day")
        return b"\0\0" * 24000
    assert asyncio.run(promo_voice.make("free", synth)) == 3
    assert asyncio.run(promo_voice.make("free", synth)) == 0
    assert len(calls) == 6 and promo_voice.missing() == []
