import test from "node:test";
import assert from "node:assert/strict";
import {
  buildContinuousLessonPlan,
  validateContinuousLessonPlan,
} from "./lesson-flow.mjs";

test("creates one connected lesson rather than detached slides", () => {
  const plan = buildContinuousLessonPlan({
    title: "المجموعات الوظيفية",
    language: "ar-LB",
    beats: [
      { concept: "الكحولات", explanation: "نبدأ بمجموعة الهيدروكسيل OH.", boardAction: "Write R–OH", estimatedSeconds: 15 },
      { concept: "الألدهيدات", explanation: "بعد أن عرفنا OH، ننتقل إلى المجموعة CHO ونقارن موضعها.", bridgeFromPrevious: "لاحظوا كيف تختلف المجموعة الجديدة عن السابقة.", boardAction: "Add R–CHO beside the first formula", estimatedSeconds: 17 },
    ],
  });

  assert.equal(plan.scenes.length, 2);
  assert.equal(plan.scenes[0].teacherContinuity, plan.scenes[1].teacherContinuity);
  assert.equal(plan.scenes[1].board.preservePreviousWork, true);
  assert.deepEqual(validateContinuousLessonPlan(plan), []);
});

test("rejects beats without spoken explanation", () => {
  assert.throws(() => buildContinuousLessonPlan({
    title: "Test",
    beats: [{ concept: "A", explanation: "First idea" }, { concept: "B" }],
  }), /Missing continuous spoken explanation/);
});
