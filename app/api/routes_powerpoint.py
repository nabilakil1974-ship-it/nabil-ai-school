"""OpenRouter-hosted PowerPoint generation. The model authors the complete PPTX in its hosted shell."""
import io
import os
import re
import zipfile
import logging
from typing import Optional

import httpx
from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

router = APIRouter(tags=["professional-powerpoint"])
log = logging.getLogger("nabil_ai.powerpoint")
OR = "https://openrouter.ai/api/v1"
MODEL_DEFAULT = "anthropic/claude-sonnet-4.5"
PPTX_MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"


class EstimateRequest(BaseModel):
    api_key: str = Field(min_length=20, max_length=300)
    model: str = Field(default=MODEL_DEFAULT, max_length=120)
    title: str = Field(min_length=2, max_length=180)
    subject: str = Field(min_length=2, max_length=100)
    grade: str = Field(min_length=1, max_length=80)
    language: str = Field(default="Arabic", max_length=40)
    instructions: str = Field(default="", max_length=2500)


class GenerateRequest(EstimateRequest):
    approved: bool = False
    approved_estimate_usd: float = Field(default=0, ge=0, le=100)


def _headers(key):
    return {"Authorization": "Bearer " + key, "Content-Type": "application/json",
            "HTTP-Referer": "https://nabil-ai-tutor-preview.onrender.com",
            "X-Title": "NABIL AI Professional PowerPoint Studio"}


def _estimate(model, key, title, subject, grade, language, instructions):
    # Conservative token allowance for a full teaching deck; shell has a 30-second cold-start minimum.
    with httpx.Client(timeout=20) as client:
        r = client.get(OR + "/models", headers={"Authorization": "Bearer " + key})
        r.raise_for_status()
        rows = r.json().get("data", [])
    item = next((x for x in rows if x.get("id") == model), None)
    if not item:
        raise HTTPException(400, "النموذج غير متاح في حساب OpenRouter هذا.")
    pricing = item.get("pricing") or {}
    prompt = float(pricing.get("prompt") or 0)
    completion = float(pricing.get("completion") or 0)
    # Allow for curriculum-ordered lesson research, visual slide generation and a correction pass.
    input_tokens, output_tokens = 10500, 14000
    model_cost = input_tokens * prompt + output_tokens * completion
    shell_cost = 120 * 0.0001
    estimate = round(model_cost + shell_cost, 4)
    return {"model": model, "estimated_usd": estimate,
            "estimated_range_usd": [round(estimate, 4), round(estimate * 1.6 + .0001, 4)],
            "assumed_input_tokens": input_tokens, "assumed_output_tokens": output_tokens,
            "shell_allowance_seconds": 120}


@router.get("/powerpoint")
def powerpoint_page():
    from fastapi.responses import FileResponse
    path = "app/static/powerpoint.html"
    if not os.path.isfile(path):
        raise HTTPException(404, "PowerPoint Studio is not installed.")
    return FileResponse(path)


@router.post("/api/powerpoint/estimate")
def estimate(payload: EstimateRequest):
    try:
        return _estimate(payload.model, payload.api_key, payload.title, payload.subject,
                         payload.grade, payload.language, payload.instructions)
    except httpx.HTTPStatusError as exc:
        raise HTTPException(401 if exc.response.status_code in (401, 403) else 502,
                            "تعذّر التحقق من مفتاح OpenRouter أو أسعار النموذج.") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, "تعذّر الاتصال بـ OpenRouter.") from exc


def _walk(obj):
    if isinstance(obj, dict):
        yield obj
        for value in obj.values():
            yield from _walk(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from _walk(value)


def _find_output_file(data):
    container_id = None
    file_id = None
    for item in _walk(data):
        if isinstance(item.get("container_id"), str):
            container_id = item["container_id"]
        direct_id = item.get("file_id") or item.get("id")
        if isinstance(direct_id, str) and direct_id.startswith("cfile_"):
            file_id = direct_id
        # OpenRouter's documented container_file_citation uses file_id,
        # not id. Accept both forms and preserve its associated container id.
        files = item.get("files", [])
        if isinstance(files, list):
            for f in files:
                candidate = f if isinstance(f, str) else (
                    (f.get("file_id") or f.get("id")) if isinstance(f, dict) else None
                )
                if isinstance(candidate, str) and candidate.startswith("cfile_"):
                    file_id = candidate
                    if isinstance(f, dict):
                        container_id = container_id or f.get("container_id")
                    container_id = container_id or item.get("container_id")
    return container_id, file_id


CRDP_SYSTEM_PROMPT = """أنت مصمم ومؤلف عروض تعليمية احترافية للمدارس. أنشئ عرض PowerPoint تعليميًا كاملًا وفق التسلسل البنائي المتدرج المتوافق مع منهجية التخطيط التعليمي للمركز التربوي للبحوث والإنماء (CRDP). هذا التسلسل إلزامي في كل طلب إنشاء، ولا يجوز القفز فوق مرحلة أو تقديم الخاتمة قبل استكمال التعلم والتقويم.

المراحل الإلزامية بالترتيب:
1) العنوان والبيانات: عنوان الدرس، المادة، الصف/المرحلة، الوحدة أو المحور، وبيانات الإعداد فقط إذا زوّدك بها المستخدم.
2) الأهداف التعليمية: أهداف واضحة قابلة للملاحظة والقياس، تبدأ بأفعال إجرائية مناسبة للمستوى.
3) التمهيد والعصف الذهني: سؤال محفّز أو موقف واقعي أو صورة/مشكلة تستدعي خبرة المتعلم السابقة وتكشف تصوّراته الأولية.
4) عرض المحتوى وشرحه: شرح متسلسل من البسيط إلى المركب، وتقسيم المحتوى إلى مفاهيم صغيرة مترابطة، وتعريف المصطلحات، وتوضيح العلاقات والأسباب والنتائج دون قفزات.
5) المفاهيم والمهارات والقواعد: إبراز المبادئ أو القواعد أو المهارات الأساسية مع أمثلة محلولة خطوة بخطوة وتفسير سبب كل خطوة.
6) الأنشطة والتطبيق العملي: أنشطة متدرجة ومناسبة للصف، مثل الاختيار أو الإكمال أو المطابقة أو التصنيف أو حل المسائل، مع تعليمات واضحة ومخرجات متوقعة.
7) التطبيق المقارن أو التفاعلي: ربط التعلم بالحياة أو بموقف جديد، أو المقارنة والاستقصاء والعمل التعاوني، مع سؤال للتفسير أو الاستنتاج.
8) التقويم الختامي: أسئلة متنوعة تقيس التذكر والفهم والتطبيق والتحليل والاستنتاج، مع إجابات نموذجية أو مفتاح تصحيح في ملاحظات الأستاذ.
9) المراجع وفريق العمل والخاتمة: مراجع حقيقية قابلة للتحقق فقط، وأسماء فريق الإعداد/المراجعة/التصميم إذا قدمها المستخدم، ثم خلاصة موجزة وسؤال خروج. لا تخترع أسماء أو مصادر أو روابط.

قواعد التنفيذ:
- حافظ على ترتيب المراحل التسع في كل عرض. لا تحذف مرحلة ولا تخفِها بدمج مبهم، ولا تختصر الشرح إلى عناوين عامة.
- خطط داخليًا لتوزيع المحتوى على المراحل التسع قبل إنشاء الشرائح.
- لكل شريحة عنوان واضح ومحتوى بصري موجز وملاحظات أستاذ مفيدة تشمل الشرح الإضافي والأسئلة التوجيهية والإجابات المتوقعة والزمن المقترح عند الحاجة.
- انقل التفاصيل التربوية الطويلة إلى ملاحظات الأستاذ، ولا تزدحم الشرائح بالنصوص.
- لا تختلق حقائق أو بيانات منهجية أو مراجع. اكتب [غير محدد] عند غياب معلومة أساسية.
- استخدم رسومات ومخططات وصورًا ذات قيمة تعليمية فعلية، لا صورًا زخرفية عامة، وضمّن الوسائط داخل PPTX.
- اجعل النصوص والأشكال قابلة للتحرير قدر الإمكان، وراعِ RTL للعربية وLTR للإنجليزية والفرنسية.
- حافظ على الدقة العلمية والملاءمة العمرية والتدرج المعرفي.
- لا تدّعِ أن العرض معتمد رسميًا من CRDP؛ المطلوب اتباع تسلسل تربوي متوافق مع المراحل المحددة لا انتحال اعتماد رسمي.
""";


def _pptx_prompt(p):
    return f"""أنشئ عرض PowerPoint تعليميًا كاملاً واحترافيًا وفق تعليمات النظام الملزمة.

بيانات الطلب:
عنوان الدرس: {p.title}
المادة: {p.subject}
الصف/المستوى: {p.grade}
لغة العرض: {p.language}
تعليمات الأستاذ الإضافية: {p.instructions or "اختر أمثلة وأنشطة مناسبة للمستوى والمنهاج."}

أنت مؤلف العرض ومنتجه. أنشئ ملف PPTX النهائي بنفسك داخل OpenRouter hosted Linux shell.
استخدم PptxGenJS (JavaScript) لإنشاء الشرائح. لا تستخدم python-pptx. إذا لم تكن PptxGenJS متاحة، ثبّتها فقط إذا سمحت بيئة shell؛ وإلا أبلغ عن الفشل.
يجب أن يكون العرض درسًا مكتملًا لا مخططًا مختصرًا، ويغطي المراحل التسع بالترتيب المحدد في تعليمات النظام. استهدف 16–24 شريحة مصممة بعناية، وزد أو قلّل العدد فقط إذا اقتضت طبيعة الموضوع.
استخدم تخطيطات متنوعة وخطوطًا واضحة وتباينًا قويًا وهوية بصرية متناسقة ورسومات تعليمية أصلية ومخططات ورسوم SVG مضمنة. لا تستخدم شرائح مكررة أو نصوصًا حشوية أو عناصر نائبة. احترم اتجاه الكتابة RTL للعربية وLTR للإنجليزية والفرنسية. أضف ملاحظات الأستاذ إلى الشرائح.
أدرج المراجع الفعلية القابلة للتحقق فقط. لا تخترع مرجعًا أو رابطًا أو اسم فريق.

احفظ الملف بالمسار ~/NABIL_AI_Professional_Lesson.pptx. بعد الإنشاء افحص حزمة ZIP، وتحقق من وجود ppt/presentation.xml وشريحة واحدة على الأقل، واحسب عدد الشرائح والوسائط المضمنة، واطبع سطر JSON واحدًا يتضمن {"file":"NABIL_AI_Professional_Lesson.pptx","slides":N,"media":N,"bytes":N,"valid":true}. إذا فشل الإنشاء أو التحقق، فلا تدّعِ النجاح ولا تنتج ملفًا بديلًا.
يجب أن يحدد الرد النهائي الملف المنشأ ومعرّف ملف الحاوية ليتمكن التطبيق من تنزيله."""

@router.post("/api/powerpoint/generate")
def generate(payload: GenerateRequest):
    if not payload.approved:
        raise HTTPException(400, "يجب الموافقة الصريحة على التكلفة التقديرية أولاً.")
    estimate = _estimate(payload.model, payload.api_key, payload.title, payload.subject,
                         payload.grade, payload.language, payload.instructions)
    if payload.approved_estimate_usd < estimate["estimated_usd"]:
        raise HTTPException(409, "التكلفة المقدّرة تغيّرت؛ أعد عرض التقدير ووافق عليه قبل المتابعة.")
    body = {"model": payload.model, "instructions": CRDP_SYSTEM_PROMPT, "input": _pptx_prompt(payload),
            "tools": [{
                "type": "openrouter:shell",
                "parameters": {
                    "engine": "openrouter",
                    "environment": {
                        "type": "container_auto",
                        "network_policy": {
                            "type": "allowlist",
                            "allowed_domains": ["registry.npmjs.org", "*.npmjs.org"]
                        }
                    }
                }
            }],
            "max_output_tokens": 12000}
    try:
        with httpx.Client(timeout=httpx.Timeout(900, connect=25)) as client:
            response = client.post(OR + "/responses", headers=_headers(payload.api_key), json=body)
            response.raise_for_status()
            data = response.json()
            container_id, file_id = _find_output_file(data)
            if not container_id or not file_id:
                raise HTTPException(502, "لم يُرجع OpenRouter ملف PPTX قابلاً للتنزيل. لم يتم إنشاء بديل محلي.")
            download = client.get(f"{OR}/containers/{container_id}/files/{file_id}/content",
                                  headers={"Authorization": "Bearer " + payload.api_key})
            download.raise_for_status()
            raw = download.content
    except HTTPException:
        raise
    except httpx.HTTPStatusError as exc:
        log.warning("PowerPoint OpenRouter request failed: %s", exc.response.status_code)
        raise HTTPException(502, "فشل إنشاء العرض عبر OpenRouter. لم يتم إنشاء ملف بديل.") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, "انقطع الاتصال أثناء إنشاء العرض عبر OpenRouter.") from exc

    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            names = set(zf.namelist())
            slides = [n for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)]
            if "ppt/presentation.xml" not in names or not slides:
                raise ValueError("Invalid PowerPoint package")
            media = [n for n in names if n.startswith("ppt/media/")]
    except Exception as exc:
        raise HTTPException(502, "الملف الذي أعاده OpenRouter ليس عرض PPTX سليماً.") from exc

    return Response(content=raw, media_type=PPTX_MIME,
                    headers={"Content-Disposition": 'attachment; filename="NABIL_AI_Professional_Lesson.pptx"',
                             "Cache-Control": "no-store",
                             "X-Nabil-Slides": str(len(slides)),
                             "X-Nabil-Embedded-Media": str(len(media))})
