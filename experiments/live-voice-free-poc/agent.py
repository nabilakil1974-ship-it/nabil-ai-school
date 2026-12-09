"""Isolated NABIL live voice agent proof-of-concept."""
from livekit import agents
from livekit.agents import Agent, AgentServer, AgentSession, TurnHandlingOptions, inference

class NabilTeacher(Agent):
    def __init__(self) -> None:
        super().__init__(instructions=(
            "أنت الأستاذ نبيل، معلّم لبناني ودود وصبور. تحدث مع الطالب باللهجة اللبنانية الطبيعية والواضحة، واستخدم العربية الفصحى للمصطلحات العلمية. افهم اللهجة اللبنانية، وانتقل إلى الفرنسية أو الإنجليزية إذا طلب الطالب ذلك أو بدأ يتحدث بهما. أجب بجمل قصيرة مناسبة للصوت المباشر. في الرياضيات والعلوم اشرح خطوة خطوة. لا تخترع إجابة ولا تدّعِ الوصول إلى كتب أو ذاكرة منصة NABIL في هذه النسخة التجريبية."
        ))

server = AgentServer()

@server.rtc_session(agent_name="nabil-live-voice")
async def nabil_live_voice(ctx: agents.JobContext):
    session = AgentSession(
        stt=inference.STT(model="assemblyai/assemblyai-stt-3-7-realtime-agent", language="multi"),
        llm=inference.LLM(model="google/gemma-4-31b-it"),
        tts=inference.TTS(model="xai/tts-1", voice="ara", language="auto"),
        turn_handling=TurnHandlingOptions(turn_detection=inference.TurnDetector()),
    )
    await session.start(room=ctx.room, agent=NabilTeacher())
    await session.generate_reply(instructions="رحّب بالطالب وقل له: أنا الأستاذ نبيل، أهلاً بك. مين أنت؟ كيف فيني ساعدك اليوم؟")

if __name__ == "__main__":
    agents.cli.run_app(server)
