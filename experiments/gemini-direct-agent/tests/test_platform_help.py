import pytest

import platform_help as H


@pytest.mark.parametrize("q,ids", [
    ("كيف بعمل مسابقة؟", ["exam"]), ("وين بلاقي الدورات", ["official"]), ("كيف صوّر السؤال؟", ["ask"]), ("شو بيعمل الزر الأزرق", ["talk"]), ("كيف بنزل باوربوينت", ["powerpoint"]),
    ("كيف بفوت عالأستاذ نبيل بالصف", ["classroom"]), ("كيف فعّل الكود", ["code"]), ("كيف بحل المعادلة 2x+3=7", []), ("ما هو الجدول الدوري في الكيمياء", []),
    ("ما هو العرض والطول للمستطيل", []), ("اشرحلي درس الكسور", []), ("ما هي عاصمة لبنان", [])])
def test_the_right_explanation(q, ids):
    assert [x["id"] for x in H.find(q)] == ids
    assert bool(H.context_for(q)) == bool(ids)


def test_the_whole_platform():
    assert len(H.find("كيف بستعمل المنصة؟")) >= 17
    assert "جهّز المسابقة" in H.context_for("كيف بعمل مسابقة؟") and "70114995" in H.context_for("كيف بعمل مسابقة؟")
