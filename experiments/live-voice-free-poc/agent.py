"""NABIL Live Voice: browser STT/TTS + LiveKit data channel + existing NABIL brain."""
import asyncio
import json
import os

import aiohttp
from livekit import agents, rtc

NABIL_BASE = os.environ.get(
    "NABIL_API_URL", "https://nabil-ai-tutor-preview.onrender.com"
).rstrip("/")
NABIL_BRAIN = NABIL_BASE + "/api/voice/ask"

server = agents.AgentServer()


@server.rtc_session(agent_name="nabil-live-voice-browser-stt-test")
async def nabil_live_voice(ctx: agents.JobContext):
    """Receive recognized text, ask the existing NABIL brain, and return text only."""
    await ctx.connect()
    room = ctx.room
    session_id = room.name
    pending = set()

    async def answer_text(question: str):
        question = question.strip()
        if not question:
            return
        try:
            timeout = aiohttp.ClientTimeout(total=65)
            async with aiohttp.ClientSession(timeout=timeout) as http:
                async with http.post(
                    NABIL_BRAIN,
                    json={"q": question[:2500], "session": session_id},
                ) as response:
                    data = await response.json(content_type=None)
            if response.status >= 400 or not data.get("ok"):
                answer = "ما قدرت أوصل إلى جواب من عقل منصة نبيل الآن. جرّب مرة ثانية."
            else:
                answer = str(data.get("answer") or "").strip()
                if not answer:
                    answer = "ما وصلني جواب من عقل منصة نبيل. جرّب صياغة السؤال من جديد."
        except Exception:
            answer = "تعذّر الاتصال بعقل منصة نبيل. تأكد من اتصال الإنترنت وحاول مجدداً."

        payload = answer[:7000].encode("utf-8")
        try:
            await room.local_participant.publish_data(
                payload, reliable=True, topic="nabil-assistant-text"
            )
        except Exception:
            # The student may have left while the brain was preparing the answer.
            pass

    def on_data(packet: rtc.DataPacket):
        if packet.topic != "nabil-user-text":
            return
        try:
            question = bytes(packet.data).decode("utf-8").strip()
        except Exception:
            return
        task = asyncio.create_task(answer_text(question))
        pending.add(task)
        task.add_done_callback(pending.discard)

    room.on("data_received", on_data)
    # Keep the worker alive for the lifetime of the student's room.
    try:
        await asyncio.Event().wait()
    finally:
        for task in pending:
            task.cancel()


if __name__ == "__main__":
    agents.cli.run_app(server)
