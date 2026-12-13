# NABIL continuous lesson video director

This package defines the teaching-flow contract for NABIL AI videos.

## Non-negotiable output

The result must feel like one teacher delivering one coherent lesson in one
classroom—not a PowerPoint deck with animated transitions.

- One consistent teacher and classroom identity from opening to conclusion.
- One connected spoken explanation, with an explicit verbal bridge between
  every major concept.
- Persistent whiteboard state: retain useful earlier work and build on it.
- Writing, formulas, diagrams, gestures, and camera movement support the
  explanation; they do not become detached slides.
- Examples and student questions are woven into the teaching flow.
- Finish with a synthesis that connects the whole lesson.

## Module

`lesson-flow.mjs` exports:

- `buildContinuousLessonPlan(lesson, options)`: creates ordered teaching beats
  and renderer-neutral continuity instructions.
- `validateContinuousLessonPlan(plan)`: reports missing narration, transitions,
  teacher continuity, or board continuity.

Each lesson beat needs a spoken `explanation` (or `narration`). Optional fields:
`concept`, `boardAction`, `example`, `bridgeFromPrevious`,
`studentPrompt`, and `estimatedSeconds`.

## Integration status

This is the first executable lesson-direction module on the
`feat/nabil-video-studio-hyperframes` branch. It is not yet connected to the
NABIL AI lesson API or HyperFrames renderer. The next integration step must feed
the generated plan into the renderer, then inspect an exported MP4 for actual
continuity before calling the video studio ready.
