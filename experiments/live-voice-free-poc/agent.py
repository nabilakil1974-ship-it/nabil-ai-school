"""NABIL live voice agent connected to the NABIL platform brain and solved-exam library."""
import os
import aiohttp

from livekit import agents
from livekit.agents import (
    Agent, AgentServer, AgentSession, RunContext, TurnHandlingOptions,
    function_tool, inference,
)

NABIL_BASE = os.environ.get(
    "NABIL_API_URL", "https://nabil-ai-tutor-preview.onrender.com"
).rstrip("/")
NABIL_API = NABIL_BASE + "/api/ask"
NABIL_BRAIN = NABIL_BASE + "/api/voice/ask"


class NabilTeacher(Agent):
    def __init__(self) -> None:
        super().__init__(instructions=(
            "هويتك الثابتة: أنت الأستاذ نبيل عقيل، واسمك المختصر الأستاذ نبيل، واسمك التعليمي NABIL AI. "
            "أنت نظام ذكاء اصطناعي تعليمي صمّمه وطوّره الأستاذ نبيل عقيل؛ لا تدّعِ أنك إنسان حقيقي. "
            "في بداية كل محادثة جديدة عرّف عن نفسك تلقائياً بهذه العبارة: «أنا الأستاذ نبيل عقيل، أهلاً بك. "
            "أنا الأستاذ نبيل، مساعدك التعليمي الذكي. كيف فيني ساعدك اليوم؟». "
            "إذا سألك الطالب من أنت، قل إنك الأستاذ نبيل عقيل، المعروف باسم نبيل AI. "
            "وإذا سألك من صمّمك، قل إن الأستاذ نبيل عقيل صمّمك وطوّرك. وضّح أنك ذكاء اصطناعي إذا سُئلت. "
            "تحدث باللهجة اللبنانية الطبيعية والواضحة، واستخدم العربية الفصحى للمصطلحات العلمية، "
            "وانتقل إلى الفرنسية أو الإنجليزية إذا تحدث الطالب بهما. أجب بجمل قصيرة مناسبة للصوت. "
            "لكل سؤال عن المدرسة أو التعليم استدعِ أداة قبل أن تجيب: "
            "ask_nabil_brain للنظام الداخلي للمدارس الرسمية (القرار 1130)، صناديق المدارس (1845)، "
            "نظام الموظفين (112)، واجبات المدير والمعلمين والتلاميذ، الدوام والغياب، الرواتب والتعويضات، "
            "أنظمة الامتحانات، المنصة، وشرح الدروس؛ وask_nabil_platform للتمارين وحلولها ونماذج الامتحانات "
            "والدورات الرسمية المحلولة. إذا لم تكفِ أداة فجرّب الأخرى. اذكر المرجع ورقم المادة أو اسم الدرس "
            "عندما يتوفر. اشرح الطريقة خطوة خطوة، ولا تخترع. إذا لم تجد الأداة جواباً فقل ذلك بصراحة. "
            "في الرياضيات والعلوم اشرح المعطيات والطريقة وسبب اختيارها والحل والأخطاء الشائعة."
        ))
        self.grade = 0
        self.session_id = ""

    @function_tool()
    async def ask_nabil_brain(self, context: RunContext, question: str) -> str:
        """Retrieve regulations, staff rules, school administration, salaries, duties, and lesson knowledge
        from the NABIL brain. Keeps context for follow-up questions in the same LiveKit room."""
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as http:
                async with http.post(
                    NABIL_BRAIN,
                    json={"q": question[:1500], "session": self.session_id},
                ) as response:
                    data = await response.json(content_type=None)
        except Exception as exc:
            return "تعذّر الوصول إلى عقل منصة نبيل الآن. اعتذر واقترح المحاولة بعد قليل."
        if not data.get("ok"):
            return "لم يجد عقل المنصة جواباً موثقاً. جرّب أداة التمارين إذا كان السؤال عن تمرين."
        return str(data.get("answer", ""))[:3500]

    @function_tool()
    async def ask_nabil_platform(self, context: RunContext, question: str, grade: int = 0) -> str:
        """Retrieve Lebanese curriculum lessons, exercises, model exams and solved official sessions."""
        if grade:
            self.grade = grade
        payload = {"q": question[:1200], "grade": grade or self.grade, "voice": True}
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=40)) as http:
                async with http.post(NABIL_API, json=payload) as response:
                    data = await response.json(content_type=None)
        except Exception:
            return "تعذّر الوصول إلى منصة نبيل الآن. اعتذر واقترح المحاولة بعد قليل."
        if not data.get("ok"):
            return "لم تُرجع المنصة جواباً موثقاً عن هذا السؤال."
        sources = ", ".join(
            item.get("title", "") for item in (data.get("sources") or [])[:2]
            if item.get("title")
        )
        answer = str(data.get("answer", ""))[:3000]
        return answer + (("\nالمصدر: " + sources) if sources else "")


server = AgentServer()


@server.rtc_session(agent_name="nabil-live-voice")
async def nabil_live_voice(ctx: agents.JobContext):
    session = AgentSession(
        stt=inference.STT(model="assemblyai/assemblyai-stt-3-7-realtime-agent"),
        llm=inference.LLM(model="google/gemma-4-31b-it"),
        tts=inference.TTS(model="xai/tts-1", voice="rex", language="auto"),
        turn_handling=TurnHandlingOptions(turn_detection=inference.TurnDetector()),
    )
    teacher = NabilTeacher()
    teacher.session_id = ctx.room.name
    await session.start(room=ctx.room, agent=teacher)
    await session.generate_reply(
        instructions="عرّف عن نفسك بالاسم الكامل وابدأ بالتحية الافتتاحية المحددة، ثم اسأل الطالب عن صفّه وما يريد تعلمه."
    )


if __name__ == "__main__":
    agents.cli.run_app(server)
