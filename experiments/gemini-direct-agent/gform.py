"""Google Form for the jobs page (26/12): the student's own title and questions («المحور | السؤال») become a Google Apps Script that
creates the form in HIS Google account (a first page about the participant, then one page per axis, a 5-point scale). No AI, free.
The same builder as the research workspace (app/api/routes_research.py on main)."""
import json
from types import SimpleNamespace
from fastapi import APIRouter, HTTPException, Request

router = APIRouter()

PARTICIPANT_PAGE = {
    "ar": {"page": "معلومات عن المشارك", "help": "الإجابات سرّية وتُستعمل لأغراض البحث العلمي فقط.",
           "name": "الاسم (اختياري)", "gender": "الجنس", "genders": ["ذكر", "أنثى"],
           "age": "العمر", "ages": ["أقل من 20 سنة", "20 – 24 سنة", "25 – 29 سنة", "30 سنة وما فوق"],
           "university": "الجامعة", "major": "الاختصاص",
           "year": "السنة الدراسية", "years": ["سنة أولى", "سنة ثانية", "سنة ثالثة", "سنة رابعة أو أكثر", "ماستر", "دكتوراه"]},
    "en": {"page": "About the participant", "help": "Answers are confidential and used for research purposes only.",
           "name": "Name (optional)", "gender": "Gender", "genders": ["Male", "Female"],
           "age": "Age", "ages": ["Under 20", "20 – 24", "25 – 29", "30 or over"],
           "university": "University", "major": "Major",
           "year": "Year of study", "years": ["First year", "Second year", "Third year", "Fourth year or more", "Master's", "Doctorate"]},
    "fr": {"page": "Informations sur le participant", "help": "Les réponses sont confidentielles et servent uniquement à la recherche.",
           "name": "Nom (facultatif)", "gender": "Sexe", "genders": ["Masculin", "Féminin"],
           "age": "Âge", "ages": ["Moins de 20 ans", "20 – 24 ans", "25 – 29 ans", "30 ans et plus"],
           "university": "Université", "major": "Spécialité",
           "year": "Année d’études", "years": ["Première année", "Deuxième année", "Troisième année", "Quatrième année ou plus", "Master", "Doctorat"]},
}


def build_google_form_script(request) -> str:
    """Generate a script the owner MUST run and authorize in their Google account.

    No Google Forms is claimed to exist from this API request alone.
    """
    cleaned = []
    for entry in request.questions:
        axis = str(entry.get("axis", "")).strip()
        item = str(entry.get("item", "")).strip()
        if not axis or not item or len(axis) > 160 or len(item) > 600:
            raise HTTPException(status_code=422, detail="Each question requires a short axis and item.")
        if "[RESEARCHER TO WRITE" in item.upper():
            raise HTTPException(status_code=422, detail="Replace placeholder items with real questions first.")
        cleaned.append({"axis": axis, "item": item})
    scales = {
        "ar": ["لا أوافق بشدة", "لا أوافق", "محايد", "أوافق", "أوافق بشدة"],
        "en": ["Strongly disagree", "Disagree", "Neutral", "Agree", "Strongly agree"],
        "fr": ["Pas du tout d’accord", "Pas d’accord", "Neutre", "D’accord", "Tout à fait d’accord"],
    }
    # JSON string literals are valid Google Apps Script (JavaScript). Escape HTML
    # metacharacters to ensure pasted user research titles cannot break the code.
    payload = json.dumps(
        {"title": request.title, "items": cleaned, "scale": scales[request.language],
         "about": PARTICIPANT_PAGE[request.language] if getattr(request, "participant_info", True) else None},
        ensure_ascii=True,
    ).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return (
        "// NABIL AI — run createNabilResearchForm in your OWN Google Apps Script account.\n"
        "// Google will request authorization; no Form is created by downloading this file.\n"
        "function createNabilResearchForm() {\n"
        "  const spec = " + payload + ";\n"
        "  const form = FormApp.create(spec.title);\n"
        "  // Divide long research questionnaires into mobile-friendly axis pages.\n"
        "  form.setProgressBar(true);\n"
        "  // First page: about the participant (the name is optional, the rest required).\n"
        "  if (spec.about) {\n"
        "    const a = spec.about;\n"
        "    form.addSectionHeaderItem().setTitle(a.page).setHelpText(a.help);\n"
        "    form.addTextItem().setTitle(a.name).setRequired(false);\n"
        "    form.addMultipleChoiceItem().setTitle(a.gender).setChoiceValues(a.genders).setRequired(true);\n"
        "    form.addMultipleChoiceItem().setTitle(a.age).setChoiceValues(a.ages).setRequired(true);\n"
        "    form.addTextItem().setTitle(a.university).setRequired(true);\n"
        "    form.addTextItem().setTitle(a.major).setRequired(true);\n"
        "    form.addListItem().setTitle(a.year).setChoiceValues(a.years).setRequired(true);\n"
        "  }\n"
        "  let currentAxis = null;\n"
        "  for (const entry of spec.items) {\n"
        "    if (entry.axis !== currentAxis) {\n"
        "      if (currentAxis !== null || spec.about) {\n"
        "        form.addPageBreakItem().setTitle(entry.axis);\n"
        "      } else {\n"
        "        form.addSectionHeaderItem().setTitle(entry.axis);\n"
        "      }\n"
        "      currentAxis = entry.axis;\n"
        "    }\n"
        "    form.addMultipleChoiceItem().setTitle(entry.item)\n"
        "      .setChoiceValues(spec.scale).setRequired(true);\n"
        "  }\n"
        "  Logger.log('Edit URL: ' + form.getEditUrl());\n"
        "  Logger.log('Response URL: ' + form.getPublishedUrl());\n"
        "}\n"
    )


def parse_lines(text: str) -> list:
    out = []
    for line in str(text or "").splitlines():
        line = line.strip().lstrip("-*•0123456789.) ").strip().strip("|").strip()
        if "|" not in line:
            continue
        axis, item = [p.strip().replace("**", "") for p in line.split("|", 1)]
        if axis and item and axis not in ("المحور", "Axis", "Axe"):
            out.append({"axis": axis, "item": item})
    return out[:120]


@router.post("/api/jobs/google-form-script")
async def google_form_script(request: Request):
    data = await request.json()
    title = str(data.get("title") or "").strip()[:500]
    language = data.get("language") if data.get("language") in ("ar", "en", "fr") else "ar"
    questions = parse_lines(data.get("questions") or "")
    if len(title) < 8:
        raise HTTPException(status_code=422, detail="اكتب عنوان الاستبيان (8 أحرف على الأقل).")
    if not questions:
        raise HTTPException(status_code=422, detail="اكتب الأسئلة، كل سطر: المحور | نص السؤال.")
    req = SimpleNamespace(title=title, language=language, questions=questions, participant_info=data.get("participant_info", True) is not False)
    return {"ok": True, "script": build_google_form_script(req), "questions": len(questions)}
