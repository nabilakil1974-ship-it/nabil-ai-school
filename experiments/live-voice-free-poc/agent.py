"""NABIL live voice agent: the working LiveKit voice layer, now connected to the NABIL platform's knowledge.

Every lesson, exercise, model exam, solved official session and prepared Telegram answer is fetched from
the platform's /api/ask (lessons + teacher guides + exams, with Nabil's solutions) through the tool below.
"""
import os

import aiohttp
from livekit import agents
from livekit.agents import Agent, AgentServer, AgentSession, RunContext, TurnHandlingOptions, function_tool, inference

NABIL_BASE = os.environ.get("NABIL_API_URL", "https://nabil-ai-tutor-preview.onrender.com").rstrip("/")
NABIL_API = NABIL_BASE + "/api/ask"
NABIL_BRAIN = NABIL_BASE + "/api/voice/ask"


class NabilTeacher(Agent):
    def __init__(self) -> None:
        super().__init__(instructions=(
            "أنت الأستاذ نبيل، معلّم لبناني ودود وصبور. تحدث مع الطالب باللهجة اللبنانية الطبيعية والواضحة، "
            "واستخدم العربية الفصحى للمصطلحات العلمية. انتقل إلى الفرنسية أو الإنجليزية إذا تحدث بهما الطالب. "
            "أجب بجمل قصيرة مناسبة للصوت. "
            "لكل سؤال عن المدرسة أو التعليم استدعِ أداة قبل أن تجيب: "
            "ask_nabil_brain للنظام الداخلي للمدارس الرسمية (القرار 1130)، صناديق المدارس (1845)، نظام الموظفين (112)، "
            "واجبات المدير والمعلمين والتلاميذ، الدوام والغياب، الرواتب والتعويضات، أنظمة الامتحانات، المنصة، وشرح الدروس؛ "
            "و ask_nabil_platform للتمارين وحلولها ونماذج الامتحانات والدورات الرسمية المحلولة. "
            "إذا لم يكفِ جواب أداة فجرّب الأخرى. اذكر المرجع (رقم القرار والمادة أو اسم الدرس) عندما تعطيه الأداة. "
            "ثم اشرح الجواب للطالب بصوتك وبكلماتك، خطوة خطوة: المعطيات، الطريقة ولماذا اخترناها، الحل، والأخطاء الشائعة، "
            "ولا تقرأ رموزاً أو روابط. إذا لم تجد الأداة جواباً، قل ذلك بصراحة ولا تخترع. "
            "اسأل الطالب عن صفّه إذا كان ذلك يساعد، وبعد كل شرح اسأله سؤالاً قصيراً لتتأكد أنه فهم."
        ))
        self.grade = 0
        self.session_id = ""

    @function_tool()
    async def ask_nabil_brain(self, context: RunContext, question: str) -> str:
        """Ask the NABIL brain (same as Nabil on Telegram): Lebanese public-school internal regulations
        (decision 1130), school funds (1845), staff statute (112), duties of principals, teachers and pupils,
        attendance, salaries and allowances, severance, exam systems, the NABIL platform, and lesson explanations.
        It remembers the previous questions of this conversation.

        Args:
            question: the user's question, complete, in their own words (include what "it" refers to).
        """
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as http:
                async with http.post(NABIL_BRAIN, json={"q": question[:1500], "session": self.session_id}) as r:
                    data = await r.json(content_type=None)
        except Exception as e:
            return "تعذّر الوصول إلى عقل منصة نبيل الآن (" + type(e).__name__ + "). اعتذر واقترح المحاولة بعد قليل."
        if not data.get("ok"):
            return "لم يجد عقل المنصة جواباً (" + str(data.get("error", ""))[:120] + "). جرّب ask_nabil_platform أو قل بصراحة إنك لا تملك المصدر."
        return str(data.get("answer", ""))[:3500]

    @function_tool()
    async def ask_nabil_platform(self, context: RunContext, question: str, grade: int = 0) -> str:
        """Get the answer from the NABIL platform: Lebanese curriculum lessons (grades 1-12), exercises with
        solutions, model exams, solved official sessions, information about the platform and teachers' salaries.

        Args:
            question: the student's question, complete, in the student's own language.
            grade: the student's school grade (1-12) if known, otherwise 0.
        """
        if grade:
            self.grade = grade
        payload = {"q": question[:1200], "grade": grade or self.grade, "voice": True}
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=40)) as http:
                async with http.post(NABIL_API, json=payload) as r:
                    data = await r.json(content_type=None)
        except Exception as e:  # network or timeout
            return "تعذّر الوصول إلى منصة نبيل الآن (" + type(e).__name__ + "). اعتذر من الطالب واقترح المحاولة بعد قليل."
        if not data.get("ok"):
            return "لم تُرجع المنصة جواباً: " + str(data.get("error", ""))[:200]
        src = ", ".join(s.get("title", "") for s in (data.get("sources") or [])[:2] if s.get("title"))
        return str(data.get("answer", ""))[:3000] + (("\n(المصدر: " + src + ")") if src else "")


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
    await session.generate_reply(instructions="رحّب بالطالب وقل له: أنا الأستاذ نبيل، أهلاً بك. بأي صف إنت؟ وشو حابب نتعلّم اليوم؟")


if __name__ == "__main__":
    agents.cli.run_app(server)
