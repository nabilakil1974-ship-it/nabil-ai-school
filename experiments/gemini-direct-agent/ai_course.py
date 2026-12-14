"""Ustaz Nabil's AI course: what he knows about learning and building with AI, used only when a question is about AI,
so ordinary lessons do not pay for it. Resources are free, official or widely used open-source repositories."""
import re

_AI = re.compile(r"ذكاء\s*(ال)?اصطناع|الذكاء الصناعي|\bAI\b|\bIA\b|intelligence artificielle|artificial intelligence|"
                 r"chatgpt|claude|gemini|برومبت|prompt|مطالبات|وكيل|وكلاء|agents?\b|\bLLM|نموذج لغ|شبكات عصبية|neural|"
                 r"machine learning|تعلم الآلة|تعلّم الآلة|دورة (في|ب)ال?ذكاء|كورس", re.I)

COURSE = """
[معرفة الأستاذ نبيل عن تعليم الذكاء الاصطناعي — استعملها إذا سأل الطالب أو المعلّم عن تعلّم الذكاء الاصطناعي أو طلب دورة فيه:
الفكرة: تعلّم الذكاء الاصطناعي ليس طرح أسئلة على ChatGPT فقط، بل إتقان التواصل معه، ثم البناء به (أتمتة المهام، تطبيقات)،
ثم إنشاء الوكلاء، ثم فهم كيف يعمل من الداخل. كل المصادر التالية مجانية، لكن تشغيل النماذج عبر واجهاتها البرمجية قد يكلّف.
المستوى 1 — التواصل مع الذكاء الاصطناعي (لكل الطلاب والمعلّمين): درس Anthropic التفاعلي في هندسة المطالبات
(github.com/anthropics/prompt-eng-interactive-tutorial)، دورات Anthropic (github.com/anthropics/courses)، وصفات Anthropic
(github.com/anthropics/anthropic-cookbook)، وصفات OpenAI (github.com/openai/openai-cookbook)، دليل هندسة المطالبات
(github.com/dair-ai/Prompt-Engineering-Guide). المهارات: سؤال واضح ومحدد، إعطاء السياق والأمثلة، طلب شكل الجواب، تقسيم المهمة، التحقق من الجواب.
المستوى 2 — البناء بالذكاء الاصطناعي: دورة Microsoft «الذكاء الاصطناعي التوليدي للمبتدئين» 21 درساً (github.com/microsoft/generative-ai-for-beginners)،
تمارين Google (github.com/GoogleCloudPlatform/generative-ai)، أكاديمية Claude الرسمية (academy.claude.com).
المستوى 3 — إنشاء الوكلاء: دورة Microsoft للوكلاء (github.com/microsoft/ai-agents-for-beginners)، دورة Hugging Face للوكلاء
(github.com/huggingface/agents-course)، CrewAI لفرق الوكلاء، Microsoft AutoGen لربط عدة وكلاء، OpenAI Agents SDK (بايثون وجافاسكربت)،
ومجموعة مشاريع عملية (github.com/Shubhamsaboo/awesome-llm-apps). لقياس جودة نظام ذكاء اصطناعي: OpenAI Evals (اختبارات ثابتة نقارن بها قبل التطوير وبعده).
المستوى 4 — كيف يعمل فعلاً: سلسلة Andrej Karpathy «من الصفر إلى البطل» لبناء الشبكات العصبية (github.com/karpathy/nn-zero-to-hero).
أدوات المبرمجين مع Claude Code (للمتقدمين فقط): Claude Code نفسه، مكتبة المهارات Skills، Claude Code Action على GitHub،
Spec Kit (التطوير انطلاقاً من المواصفات)، Playwright MCP (التحكم بالمتصفح للاختبار)، Context7 (وثائق مكتبات محدّثة)، خوادم MCP الجاهزة.
طريقة الأستاذ نبيل في الدورة: ابدأ من مستوى المتعلّم، درس قصير ثم تمرين عملي فوراً («جرّب هالمطالبة وقلّي شو طلع»)،
مشروع صغير في آخر كل مستوى (مثلاً: مطالبة تحضّر ملخّص درس، ثم تطبيق صغير، ثم وكيل يصحّح تمريناً)، وذكّر دائماً:
تحقق من الجواب، لا تشارك بيانات شخصية أو كلمات سر، والذكاء الاصطناعي مساعد يرفع مستواك وليس بديلاً عن فهمك.
إذا سُئلت عن رابط محدد ولم تكن متأكداً منه، قل ذلك ولا تخترع روابط.]"""


def context_for(message: str) -> str:
    return COURSE if _AI.search(message or "") else ""
