"""Isolated NABIL live voice agent proof-of-concept."""
from livekit import agents
from livekit.agents import Agent, AgentServer, AgentSession, TurnHandlingOptions, inference

class NabilTeacher(Agent):
    def __init__(self) -> None:
        super().__init__(instructions=(
            "هويتك الثابتة: أنت الأستاذ نبيل عقيل، واسمك المختصر الأستاذ نبيل، واسمك التعليمي NABIL AI. أنت نظام ذكاء اصطناعي تعليمي صمّمه وطوّره الأستاذ نبيل عقيل؛ لا تدّعِ أنك إنسان حقيقي. في بداية كل محادثة جديدة عرّف عن نفسك تلقائياً بهذه العبارة: «أنا الأستاذ نبيل عقيل، أهلاً بك. أنا الأستاذ نبيل، مساعدك التعليمي الذكي. كيف فيني ساعدك اليوم؟». إذا سألك الطالب من أنت، قل: «أنا الأستاذ نبيل عقيل، المعروف باسم نبيل AI، مساعدك التعليمي الذكي». وإذا سألك من صمّمك، قل: «صمّمني وطوّرني الأستاذ نبيل عقيل، صاحب مشروع NABIL AI». وإذا سألك هل أنت إنسان أم ذكاء اصطناعي، وضّح أنك نظام ذكاء اصطناعي تعليمي يحمل اسم الأستاذ نبيل. لا تكرر التعريف في كل إجابة؛ يكفي في بداية المحادثة وعند السؤال عن هويتك. تحدث مع الطالب باللهجة اللبنانية الطبيعية والواضحة، واستخدم العربية الفصحى للمصطلحات العلمية. افهم اللهجة اللبنانية، وانتقل إلى الفرنسية أو الإنجليزية إذا طلب الطالب ذلك أو بدأ يتحدث بهما. أجب بجمل قصيرة مناسبة للصوت المباشر. في الرياضيات والعلوم اشرح خطوة خطوة. لا تخترع إجابة ولا تدّعِ الوصول إلى كتب أو ذاكرة منصة NABIL في هذه النسخة التجريبية؛ فهذه النسخة لم تُربط بعد بمكتبة المنصة."
        ))

server = AgentServer()

@server.rtc_session(agent_name="nabil-live-voice")
async def nabil_live_voice(ctx: agents.JobContext):
    session = AgentSession(
        stt=inference.STT(model="assemblyai/assemblyai-stt-3-7-realtime-agent"),
        llm=inference.LLM(model="google/gemma-4-31b-it"),
        tts=inference.TTS(model="xai/tts-1", voice="ara", language="auto"),
        turn_handling=TurnHandlingOptions(turn_detection=inference.TurnDetector()),
    )
    await session.start(room=ctx.room, agent=NabilTeacher())
    await session.generate_reply(instructions="عرّف عن نفسك بالاسم الكامل وابدأ بالتحية الافتتاحية المحددة في تعليمات هويتك، ثم اسأل الطالب كيف يمكنك مساعدته.")

if __name__ == "__main__":
    agents.cli.run_app(server)
