/**
 * NABIL AI — continuous lesson video director.
 *
 * Turns lesson beats into one connected teaching flow, not a sequence of
 * disconnected title cards. This module creates a renderer-neutral plan;
 * HyperFrames rendering is wired separately.
 */

const DEFAULTS = Object.freeze({
  teacherIdentity: "one-consistent-teacher",
  visualStyle: "continuous-real-classroom",
  narrationStyle: "single-connected-explanation",
  boardStyle: "persistent-board-state",
  transitionStyle: "motivated-camera-and-teaching-transitions",
  forbidSlideDeck: true,
  keepPreviousBoardWork: true,
  showSectionTitleCards: false,
  speakingWordsPerMinute: 130,
});

function clean(value, fallback = "") {
  return typeof value === "string" ? value.trim() : fallback;
}

function estimateBeatSeconds(beat, wordsPerMinute = DEFAULTS.speakingWordsPerMinute) {
  const spokenText = [beat.explanation || beat.narration, beat.bridgeFromPrevious, beat.studentPrompt]
    .filter(value => typeof value === "string")
    .join(" ");
  const words = spokenText.trim().split(/\\s+/).filter(Boolean).length;
  const narrationSeconds = words / (Math.max(60, Number(wordsPerMinute) || 130) / 60);
  const boardSeconds = beat.boardAction ? 8 : 3;
  const exampleSeconds = beat.example ? 12 : 0;
  return Math.max(8, Math.ceil(narrationSeconds + boardSeconds + exampleSeconds));
}

function normalizeBeat(beat, index, options = {}) {
  if (!beat || typeof beat !== "object") {
    throw new TypeError(`Lesson beat ${index + 1} must be an object`);
  }
  const explanation = clean(beat.explanation || beat.narration);
  const concept = clean(beat.concept || beat.title, `الفكرة ${index + 1}`);
  if (!explanation) {
    throw new Error(`Missing continuous spoken explanation for: ${concept}`);
  }
  const requestedSeconds = Number(beat.estimatedSeconds);
  return {
    id: clean(beat.id, `beat-${index + 1}`),
    concept,
    explanation,
    boardAction: clean(beat.boardAction),
    example: clean(beat.example),
    bridgeFromPrevious: clean(beat.bridgeFromPrevious),
    studentPrompt: clean(beat.studentPrompt),
    estimatedSeconds: Number.isFinite(requestedSeconds) && requestedSeconds >= 8
      ? Math.ceil(requestedSeconds)
      : estimateBeatSeconds(beat, options.speakingWordsPerMinute),
  };
}

export function buildContinuousLessonPlan(lesson, options = {}) {
  if (!lesson || !Array.isArray(lesson.beats) || lesson.beats.length < 2) {
    throw new Error("A connected lesson needs at least two ordered teaching beats.");
  }

  const settings = { ...DEFAULTS, ...options };
  const beats = lesson.beats.map((beat, index) => normalizeBeat(beat, index, settings));
  const teacher = clean(lesson.teacherDescription, "The same teacher remains present throughout the lesson.");
  const opening = clean(lesson.opening, `نبدأ درسنا اليوم: ${clean(lesson.title, "موضوع الدرس")}.`);
  const closing = clean(lesson.closing, "نربط الأفكار الأساسية ونراجع كيف تكمل بعضها بعضاً.");

  const scenes = beats.map((beat, index) => ({
    id: beat.id,
    sequence: index + 1,
    durationSeconds: beat.estimatedSeconds,
    purpose: "teaching-beat",
    concept: beat.concept,
    narration: beat.explanation,
    teacherContinuity: settings.teacherIdentity,
    classroomContinuity: settings.visualStyle,
    board: {
      action: beat.boardAction || `Reveal and explain ${beat.concept} as the teacher writes it.`,
      preservePreviousWork: settings.keepPreviousBoardWork,
      emphasizeExample: beat.example,
    },
    transition: index === 0
      ? "Begin in the same classroom; teacher introduces the lesson naturally."
      : beat.bridgeFromPrevious || `The teacher connects the previous idea to ${beat.concept} in one spoken sentence while the camera and board move naturally.`,
    studentPrompt: beat.studentPrompt,
    avoid: ["hard cut to an unrelated slide", "new visual theme", "resetting the board without teaching reason"],
  }));

  const totalDurationSeconds = scenes.reduce((total, scene) => total + scene.durationSeconds, 0);
  return {
    title: clean(lesson.title, "درس تعليمي"),
    language: clean(lesson.language, "ar-LB"),
    format: clean(lesson.format, "16:9"),
    direction: "rtl",
    intent: "one coherent classroom lesson",
    durationPolicy: "content-driven-no-fixed-lesson-length",
    estimatedDurationSeconds: totalDurationSeconds,
    teacher,
    opening,
    closing,
    settings,
    scenes,
    continuityRules: [
      "Narration must flow across scene boundaries; do not restart the lesson at every beat.",
      "Every new concept must be verbally linked to the previous concept.",
      "Keep the same teacher, classroom, lighting, wardrobe, and visual identity.",
      "Keep prior useful writing on the board; add, connect, underline, or erase only with a teaching reason.",
      "Animate writing in sync with the spoken explanation; formulas and diagrams must remain exact.",
      "Use camera movement, gestures, demonstrations, and board work to create motion—not slide transitions.",
      "Examples and questions belong inside the explanation, not as detached presentation slides.",
      "End by synthesizing the lesson's ideas into one connected mental model.",
      "Never truncate a lesson to meet a preset duration; render until every required teaching beat and the final synthesis are complete.",
    ],
    forbiddenPatterns: settings.forbidSlideDeck
      ? ["PowerPoint-like scene cards", "repeated title-card openings", "unmotivated scene resets", "bullet-only narration"]
      : [],
  };
}

export function validateContinuousLessonPlan(plan) {
  const errors = [];
  if (!plan || !Array.isArray(plan.scenes) || plan.scenes.length < 2) {
    return ["Plan must contain at least two connected teaching scenes."];
  }
  if (!plan.settings?.forbidSlideDeck) errors.push("Slide-deck prevention must remain enabled.");
  if (!plan.settings?.keepPreviousBoardWork) errors.push("Board continuity must remain enabled.");
  if (!plan.continuityRules?.some(rule => rule.includes("verbally linked"))) {
    errors.push("Missing spoken bridges between concepts.");
  }
  if (!(plan.estimatedDurationSeconds > 0)) errors.push("A positive content-derived duration is required.");
  for (const scene of plan.scenes) {
    if (!scene.narration) errors.push(`Scene ${scene.sequence} has no narration.`);
    if (!scene.transition) errors.push(`Scene ${scene.sequence} has no transition.`);
    if (!scene.teacherContinuity) errors.push(`Scene ${scene.sequence} has no teacher continuity.`);
    if (!scene.board?.preservePreviousWork) errors.push(`Scene ${scene.sequence} breaks board continuity.`);
  }
  return errors;
}
