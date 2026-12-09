"""Isolated NABIL live voice agent proof-of-concept.

Uses LiveKit Inference; no Gemini/Claude/OpenAI/DeepSeek API keys.
The NABIL Mind/lesson solver is intentionally not connected in this first test.
"""
from livekit import agents
from livekit.agents import Agent, AgentServer, AgentSession, inference


class NabilTeacher(Agent):
    def __init__(self) -> None:
        super().__init__(
            instructions=(
                "أنت الأستاذ نبيل، معلّم لبناني ودود وصبور. "
                "تحدث مع الطالب بالعربية الواضحة، وافهم اللهجة اللبنانية. "
                "يمكنك الانتقال إلى الفرنسية أو الإنجليزية إذا طلب الطالب. "
                "أجب بصوت طبيعي وبجمل قصيرة مناسبة للمحادثة المباشرة. "
                "في الرياضيات والعلوم اشرح خطوة خطوة، ولا تدّعِ أنك تحققت "
                "من حل أو معلومة إذا لم تفعل. اسأل سؤالاً توضيحياً عند الحاجة. "
                "أنت نموذج تجريبي ولا تدّعِ الوصول إلى مكتبة دروس NABIL أو ذاكرته."
            )
        )


server = AgentServer()


@server.rtc_session(agent_name="nabil-live-voice")
async def nabil_live_voice(ctx: agents.JobContext):
    session = AgentSession(
        stt=inference.STT(
            model="assemblyai/assemblyai-stt-3-7-realtime-agent",
            language="ar",
        ),
        llm=inference.LLM(model="google/gemma-4-31b-it"),
        tts=inference.TTS(
            model="fishaudio/s3-pro",
            voice="fa4c9eb3dccc4806b382b40d61c6b10a",
        ),
        turn_handling=agents.TurnHandlingOptions(
            turn_detection=inference.TurnDetector(),
        ),
    )

    await session.start(room=ctx.room, agent=NabilTeacher())
    await session.generate_reply(
        instructions="رحّب بالطالب بالعربية وقل له إنك جاهز لسماع سؤاله."
    )


if __name__ == "__main__":
    agents.cli.run_app(server)
