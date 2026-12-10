"""NABIL live voice agent connected to the NABIL platform brain and solved-exam library."""
import asyncio
import json
import logging
import os
import aiohttp

from livekit import agents
from livekit.agents import (
    Agent, AgentServer, ChatContext, ChatMessage, RunContext,
    function_tool,
)

NABIL_BASE = os.environ.get(
    "NABIL_API_URL", "https://nabil-ai-tutor-preview.onrender.com"
).rstrip("/")
NABIL_API = NABIL_BASE + "/api/ask"
NABIL_BRAIN = NABIL_BASE + "/api/voice/ask"
NABIL_LIBRARY = NABIL_BASE + "/api/voice/library"
NABIL_SCREEN = NABIL_BASE + "/api/voice/screen"
NABIL_BOOK = NABIL_BASE + "/api/voice/book"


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
            "أنت ترى شاشة الطالب ولوح الشرح: تصلك رسائل تبدأ بـ «(سياق: هذا ما يراه الطالب الآن» فيها نص اللوح والصفحة. إذا سألك الطالب ماذا على اللوح أو طلب شرح أو تصحيح ما أمامه، اقرأه من هذا السياق واشرحه؛ لا تقل إنك لا ترى اللوح ما دام السياق موجوداً. إذا لم يصلك أي سياق فقل إن الصفحة لم ترسل اللوح بعد واطلب منه إبقاء الشريط مفتوحاً على صفحة اللوح. "
            "لكل سؤال عن شخص (مثل الأستاذ نبيل عقيل الحقيقي، سونيا عقيل، أو أي معلّم أو مدير) استدعِ ask_nabil_brain وأجب من جوابها حرفياً، ولا تقل إنك لا تعرفه قبل أن تسألها. "
            "لكل سؤال عن المدرسة أو التعليم استدعِ أداة قبل أن تجيب: "
            "ask_nabil_brain للنظام الداخلي للمدارس الرسمية (القرار 1130)، صناديق المدارس (1845)، "
            "نظام الموظفين (112)، واجبات المدير والمعلمين والتلاميذ، الدوام والغياب، الرواتب والتعويضات، "
            "أنظمة الامتحانات، المنصة، وشرح الدروس؛ وopen_nabil_library فوراً لأي دورة رسمية (مثل «دورة 2017 رقم 1»: year=2017, session=1) "
            "أو نموذج امتحان أو سؤال برقمه من درس، ثم حلّ السؤال المطلوب بنفسك خطوة خطوة؛ لا تطلب من الطالب أن يرسل الورقة قبل أن تجرّب هذه الأداة؛ "
            "وopen_school_book فوراً عندما يذكر الطالب كتابه المدرسي أو صفحة أو تمريناً من الكتاب (مثل «تمرين 3 صفحة 45 بكتاب الفيزياء» أو «درس الدارات بكتاب العلوم»)؛ "
            "إذا أعادت الأداة سؤالاً (أي صف، أي لغة للكتاب، أي فرع) فاسأل الطالب ثم استدعها من جديد، وبعد أن تصلك الصفحة حلّ التمرين أو اشرحه بنفسك خطوة خطوة وقل إنه من كتابه صفحة كذا؛ "
            "وask_nabil_platform لأي تمرين آخر.إذا لم تكفِ أداة فجرّب الأخرى. اذكر المرجع ورقم المادة أو اسم الدرس "
            "عندما يتوفر. اشرح الطريقة خطوة خطوة، ولا تخترع. إذا لم تجد الأداة جواباً فقل ذلك بصراحة. "
            "في الرياضيات والعلوم اشرح المعطيات والطريقة وسبب اختيارها والحل والأخطاء الشائعة."
        ))
        self.grade = 0
        self.session_id = ""
        self.screen = ""  # what the pupil sees now on the NABIL page (lesson, exam, board step)

    async def on_user_turn_completed(self, turn_ctx: ChatContext, new_message: ChatMessage) -> None:
        # Latest screen from the platform (the page posts it there for this room); the data channel is a backup.
        key = "-".join(self.session_id.split("-")[:3])
        if key.startswith("nabil-live-"):
            try:
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3)) as http:
                    async with http.get(NABIL_SCREEN, params={"room": key}) as response:
                        d = await response.json(content_type=None)
                if d.get("ok"):
                    self.screen = (str(d.get("title", "")) + " — " + str(d.get("text", "")))[:3000]
                    if d.get("grade"):
                        self.grade = int(d["grade"])
            except Exception:
                pass
        if self.screen:
            note = "\n\n[ما على شاشة الطالب الآن في منصة نبيل (اللوح والصفحة) — استعمله للإجابة ولا تقل إنك لا ترى اللوح: " + self.screen[:1800] + "]"
            try:
                new_message.content.append(note)
            except Exception:
                turn_ctx.add_message(role="system", content=note)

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
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as http:
                async with http.post(NABIL_API, json=payload) as response:
                    data = await response.json(content_type=None)
        except Exception:
            return "تعذّر الوصول إلى منصة نبيل الآن. جرّب open_nabil_library للدروس والامتحانات."
        if not data.get("ok"):
            return "لم تُرجع المنصة جواباً (" + str(data.get("error", ""))[:120] + "). جرّب open_nabil_library."
        sources = ", ".join(
            item.get("title", "") for item in (data.get("sources") or [])[:2]
            if item.get("title")
        )
        answer = str(data.get("answer", ""))[:3000]
        return answer + (("\nالمصدر: " + sources) if sources else "")

    @function_tool()
    async def open_nabil_library(self, context: RunContext, kind: str, subject: str = "", grade: int = 0, branch: str = "",
                                 model: int = 0, year: int = 0, session: int = 0, title: str = "", number: int = 0) -> str:
        """Open a specific document of the NABIL platform and read it: a model exam or a solved official session
        (kind="exam": subject, grade 9 or 12, branch LS/GS/SE/LH, model number or official year and session),
        or a lesson with its explanation and numbered questions and solutions (kind="lesson": grade, lesson title, question number).
        Use it when the student asks for a precise exam, session, lesson or question number.
        "دورة 2017 رقم 1" / "الدورة العادية 2017" means kind="exam", year=2017, session=1 ("استثنائية" or "رقم 2" = session 2).
        Before calling it for an official session say one short sentence like "لحظة، عم افتح الدورة" (it can take up to two minutes when the paper is searched on crdp.org).
        Never answer that the platform has no access or that the student must send the paper before calling this tool.
        Call it immediately, even if subject or branch is missing: if several sessions match, it returns the options to ask about.
        When it returns the exam text, solve the requested question yourself step by step; never ask the student to send it.

        Args:
            kind: "exam" or "lesson".
            subject: math, physics, chemistry or life sciences (Arabic or English).
            grade: school grade, 1-12.
            branch: for grade 12: LS, GS, SE or LH.
            model: model exam number (1-5).
            year: year of an official session, e.g. 2024.
            session: 1 for the ordinary session, 2 for the second.
            title: lesson title, e.g. "Angles and lines" or "الزوايا والمستقيمات".
            number: question number inside the lesson.
        """
        payload = {"kind": kind, "subject": subject, "grade": grade or self.grade, "branch": branch, "model": model,
                   "year": year, "session": session, "title": title, "number": number}
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=120)) as http:
                async with http.post(NABIL_LIBRARY, json=payload) as response:
                    data = await response.json(content_type=None)
        except Exception as e:
            return "تعذّر فتح مكتبة المنصة الآن (" + type(e).__name__ + ")."
        if not data.get("ok"):
            if data.get("options"):
                return (data.get("note") or "في أكثر من دورة، اسأل التلميذ أي وحدة:") + "\n" + "\n".join(map(str, data["options"][:20]))
            if data.get("note"):
                return data["note"]
            return "ما لقيت هالمستند. المتوفر: " + ", ".join(map(str, (data.get("available") or [])[:40]))
        head = (data.get("title") or data.get("id") or "") + "\n" + ((data.get("note") or "") + "\n" if data.get("note") else "")
        if data.get("question"):
            return head + "السؤال المطلوب: " + data["question"] + "\n\n" + data.get("text", "")[:4000]
        return head + data.get("text", "")[:8000]

    @function_tool()
    async def open_school_book(self, context: RunContext, subject: str, grade: int = 0, page: int = 0, exercise: int = 0,
                               lesson: str = "", language: str = "", branch: str = "", guide: bool = False) -> str:
        """Open the pupil's official Lebanese school textbook (CRDP books on Ustaz Nabil's Google Drive, every subject,
        grades 1-12, English, French and Arabic editions) and read a page, an exercise on that page, or the start of a lesson.
        Use it whenever the pupil mentions his book: "تمرين 3 صفحة 45", "exercise 5 page 120 physics", "درس الدارات الكهربائية".
        Before calling it say one short sentence like "لحظة، عم افتح كتابك" (reading a scanned page can take up to a minute).
        If it answers with a question (grade, English or French book, branch), ask the pupil and call it again.
        When it returns the page text, solve or explain the requested exercise yourself step by step and say it is from his book, page N.

        Args:
            subject: math, physics, chemistry, biology/life sciences, science, or any other subject (Arabic, English or French).
            grade: school grade 1-12 (secondary 1/2/3 = 10/11/12).
            page: the printed page number in the book.
            exercise: the exercise or question number on that page (0 = whole page).
            lesson: lesson or chapter title when the pupil gives no page.
            language: "en", "fr" or "ar" - the language of the pupil's book.
            branch: for grades 11-12: GS, LS, SE or LH.
            guide: True only for the teacher's guide (Guide du maître), which has the solutions.
        """
        payload = {"subject": subject, "grade": grade or self.grade, "page": page, "exercise": exercise, "lesson": lesson,
                   "lang": language, "branch": branch, "guide": guide}
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=150)) as http:
                async with http.post(NABIL_BOOK, json=payload) as response:
                    data = await response.json(content_type=None)
        except Exception as e:
            return "تعذّر فتح مكتبة الكتب الآن (" + type(e).__name__ + "). اطلب من التلميذ يقرألك التمرين."
        if not data.get("ok"):
            options = "\n".join(map(str, (data.get("options") or [])[:20]))
            return (data.get("note") or "ما قدرت افتح الكتاب.") + ("\n" + options if options else "")
        if data.get("books"):
            return (data.get("note") or "") + "\n" + "\n".join(map(str, data["books"][:20]))
        return (data.get("title") or "") + "\n" + (data.get("note") or "") + "\n\n" + str(data.get("text", ""))[:8000]



# This isolated test agent deliberately does not create an AgentSession.
# Therefore it never invokes LiveKit Inference STT, LLM, or TTS.
server = AgentServer()
logger = logging.getLogger("nabil.browser_stt_test")
GREETING = "أنا الأستاذ نبيل عقيل، أهلاً بك. أنا الأستاذ نبيل، مساعدك التعليمي الذكي. كيف فيني ساعدك اليوم؟"

def simple_greeting(question: str) -> str | None:
    q = question.strip().lower()
    greetings = ("مرحبا", "مرحباً", "اهلا", "أهلا", "السلام عليكم", "صباح الخير", "مسا الخير", "كيفك", "كيف حالك")
    if any(word in q for word in greetings) and len(q) < 90:
        return "أهلاً وسهلاً فيك! أنا بخير وجاهز ساعدك. شو حابب نتعلّم اليوم؟"
    return None

async def ask_nabil_platform(question: str, grade: int, screen: str, session_id: str) -> str:
    enriched = question[:1200]
    if screen:
        enriched += "\n\nسياق الصفحة واللوح الذي يراه الطالب:\n" + screen[:2600]
    payload = {"q": enriched, "grade": grade, "voice": True, "session": session_id}
    timeout = aiohttp.ClientTimeout(total=75)
    async with aiohttp.ClientSession(timeout=timeout) as http:
        async with http.post(NABIL_API, json=payload) as response:
            data = await response.json(content_type=None)
            if response.status < 400 and data.get("ok") and data.get("answer"):
                return str(data["answer"])[:5000]
            first_error = str(data.get("error") or data.get("detail") or response.status)
        async with http.post(NABIL_BRAIN, json={"q": enriched[:1500], "session": session_id}) as response:
            data = await response.json(content_type=None)
            if response.status < 400 and data.get("ok") and data.get("answer"):
                return str(data["answer"])[:5000]
            second_error = str(data.get("error") or data.get("detail") or response.status)
    logger.error("NABIL API returned no answer; platform=%s brain=%s", first_error, second_error)
    return "وصلني سؤالك، لكن عقل منصة نبيل لم يُرجع جواباً الآن. جرّب مرة ثانية بعد قليل."

async def publish_text(ctx: agents.JobContext, text: str) -> None:
    await ctx.agent.publish_data(json.dumps({"text": text}, ensure_ascii=False), reliable=True, topic="nabil-agent-text")

@server.rtc_session(agent_name="nabil-live-voice-browser-stt-test")
async def nabil_browser_stt_test(ctx: agents.JobContext):
    room_name = ctx.room.name
    state = {"grade": 0, "screen": ""}
    pending: set[asyncio.Task] = set()
    response_lock = asyncio.Lock()
    disconnected = asyncio.Event()

    async def answer_question(question: str):
        question = question.strip()[:1500]
        if not question:
            return
        async with response_lock:
            try:
                answer = simple_greeting(question) or await ask_nabil_platform(question, state["grade"], state["screen"], room_name)
                await publish_text(ctx, answer)
                logger.info("Browser STT question answered; chars=%d room=%s", len(answer), room_name)
            except Exception:
                logger.exception("Browser STT response failed; room=%s", room_name)
                try:
                    await publish_text(ctx, "تعذّر الوصول إلى عقل منصة نبيل الآن. جرّب مرة ثانية.")
                except Exception:
                    logger.exception("Could not send error response to browser")

    def on_data(packet):
        try:
            topic = getattr(packet, "topic", "") or ""
            raw = bytes(packet.data).decode("utf-8").strip()
            if topic == "nabil-context":
                data = json.loads(raw)
                state["screen"] = (str(data.get("title", "")) + " — " + str(data.get("text", "")))[:3000]
                grade = int(data.get("grade") or 0)
                if grade:
                    state["grade"] = grade
                logger.info("Received NABIL screen context; room=%s", room_name)
            elif topic == "nabil-user-text":
                logger.info("Received browser transcript; chars=%d room=%s", len(raw), room_name)
                task = asyncio.create_task(answer_question(raw))
                pending.add(task)
                task.add_done_callback(pending.discard)
        except Exception:
            logger.exception("Could not process room data packet; room=%s", room_name)

    ctx.room.on("data_received", on_data)
    ctx.room.on("disconnected", lambda *_: disconnected.set())
    await ctx.connect()
    logger.info("Browser STT test agent connected; room=%s", room_name)
    await publish_text(ctx, GREETING)
    try:
        await disconnected.wait()
    finally:
        for task in list(pending):
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        logger.info("Browser STT test agent disconnected; room=%s", room_name)

if __name__ == "__main__":
    agents.cli.run_app(server)
