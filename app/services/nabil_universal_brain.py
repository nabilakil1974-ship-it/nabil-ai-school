"""NABIL AI's lightweight central planning layer.

This module deliberately does not create provider clients. All model calls,
quota handling, cooldowns and provider failover remain owned by ai_gateway.
"""
from __future__ import annotations

import re
from typing import Any, Mapping


_PART_HEADER = re.compile(
    r"^\\s*(?:(?:السؤال|التمرين|المسألة|الجزء)\\s*(?:رقم\\s*)?[0-9٠-٩]+"
    r"|(?:أولاً|اولا|ثانياً|ثانيا|ثالثاً|ثالثا|رابعاً|رابعا|خامساً|خامسا|سادساً|سادسا)"
    r"|[0-9٠-٩]+\\s*[.)、:-]|[أ-ي]\\s*[.)、:-])\\s*",
    re.IGNORECASE,
)


def _clean(value: Any) -> str:
    if value is None:
        return ""
    return re.sub(r"\\r\\n?", "\\n", str(value)).strip()


def analyze_question_structure(question: Any) -> dict[str, Any]:
    """Split only clearly marked top-level parts; preserve all source text."""
    text = _clean(question)
    if not text:
        return {"is_multi_part": False, "parts_count": 0, "parts": []}

    parts: list[dict[str, Any]] = []
    current_title = "السؤال الرئيسي"
    current_lines: list[str] = []

    def flush() -> None:
        nonlocal current_lines
        content = "\\n".join(current_lines).strip()
        if content:
            parts.append({
                "index": len(parts) + 1,
                "label": current_title,
                "content": content,
            })
        current_lines = []

    for line in text.split("\\n"):
        stripped = line.strip()
        if not stripped:
            if current_lines and current_lines[-1] != "":
                current_lines.append("")
            continue
        if _PART_HEADER.match(stripped):
            flush()
            current_title = stripped
            current_lines = [stripped]
        else:
            current_lines.append(stripped)

    flush()
    if not parts:
        parts = [{"index": 1, "label": "السؤال الرئيسي", "content": text}]

    return {
        "is_multi_part": len(parts) > 1,
        "parts_count": len(parts),
        "parts": parts,
    }


def build_reasoning_plan(part: Mapping[str, Any], context: Mapping[str, Any] | None = None) -> list[str]:
    ctx = context if isinstance(context, Mapping) else {}
    subject = _clean(ctx.get("subject"))
    scope = f" في مادة {subject}" if subject else ""
    label = _clean(part.get("label")) or "هذا الجزء"
    return [
        f"فهم المطلوب والمعطيات في {label}{scope}.",
        "اختيار المفهوم أو القانون أو المهارة المناسبة، والتحقق من شروط استعمالها.",
        "تنفيذ الحل بترتيب واضح مع إظهار الحسابات والوحدات أو التعليل عند الحاجة.",
        "مراجعة النتيجة ومطابقتها مع المطلوب، ثم إبراز الجواب النهائي.",
    ]


def build_universal_brain_directive(
    message: Any,
    context: Mapping[str, Any] | None = None,
    *,
    source_backed: bool = False,
) -> str:
    """Build a compact planning directive without replacing the live tutor prompt."""
    ctx = context if isinstance(context, Mapping) else {}
    structure = analyze_question_structure(message)
    subject = _clean(ctx.get("subject")) or "غير محددة"
    grade = _clean(ctx.get("grade")) or "غير محدد"
    branch = _clean(ctx.get("branch")) or "غير محدد"
    lesson = _clean(ctx.get("lesson")) or "غير محدد"

    lines = [
        "NABIL_UNIVERSAL_BRAIN_PLANNER_V1 — طبقة تخطيط مساندة، ولا تستبدل تعليمات المادة أو ضوابط المنصة.",
        f"السياق: المادة={subject}؛ الصف={grade}؛ الفرع={branch}؛ الدرس={lesson}.",
        f"بنية الطلب: {'متعدد الأجزاء (' + str(structure['parts_count']) + ')' if structure['is_multi_part'] else 'سؤال واحد أو أجزاء غير معنونة بوضوح'}.",
        "خطّط قبل الإجابة: حدّد المطلوب والمعطيات، استدعِ القاعدة/المهارة الملائمة، نفّذ الخطوات، ثم راجع النتيجة والوحدات والتعليل.",
        "أجب عن كل جزء ظاهر وبالترتيب. لا تسقط الفروع التابعة ولا تفترض أن الجزء اللاحق مستقل إذا كان يعتمد على نتيجة سابقة.",
        "لا تخترع معطيات أو قيماً أو مراجع أو رسومات. إذا كان عنصر غير مقروء أو ناقصاً، صرّح بذلك وحدّد أثره.",
        "حافظ على لغة المادة ومستوى الصف، وافصل بين خطوات الحل والنتيجة النهائية، واذكر سبب اختيار القانون عند الحاجة.",
    ]
    if source_backed:
        lines.append(
            "مصدر الدرس/الكتاب مقيّد بالمقاطع والصفحات المسترجعة فعلياً في الطلب؛ لا تضف محتوى منسوباً إلى الكتاب ما لم يظهر في المصدر المتاح."
        )
    return "\\n".join(lines)
