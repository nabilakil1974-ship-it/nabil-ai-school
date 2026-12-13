# NABIL Video Studio — renderer/tool evaluation

## Current architecture
- The NABIL lesson planner is the source of truth for pedagogy, curriculum, Arabic narration, scientific correctness and continuity.
- HyperFrames is the primary candidate renderer: HTML/CSS/JS timeline to deterministic MP4 (Apache-2.0).
- givemotion is pinned as an optional second HTML-to-video renderer (MIT), for controlled comparison and agent-assisted preview/render workflows.
- Manim Community is a specialist renderer for exact mathematical/scientific diagrams and transformations (MIT); it is not a teacher/avatar generator.
- FFmpeg is the media assembly layer for muxing narration, ambience, teacher footage, captions and rendered animation.

## Pinned sources
- HyperFrames: https://github.com/heygen-com/hyperframes
  - Current NABIL pin: f008695769a8a5c2365f4c12c1d79da51d8a9f4d
  - License: Apache-2.0
- givemotion: https://github.com/givemotion/givemotion
  - Pin: 5d7080a6b2c2481bccdf261f182a59bff424e1b9
  - License: MIT
  - Requires Node.js 20+, FFmpeg and Chrome (detected or installed by its CLI).
  - No per-video service fee is advertised; compute/storage still have costs.
- Manim Community: https://github.com/ManimCommunity/manim
  - License: MIT
  - Use only for optional scientific animation segments after validating Arabic labels, formula rendering and runtime size.
- Motion Canvas: https://github.com/motion-canvas/motion-canvas
  - License: MIT
  - Alternative timeline/animation authoring tool; do not add a second full runtime until comparative tests justify it.
- Remotion: https://github.com/remotion-dev/remotion
  - Source-available license with commercial conditions; not selected as default because we prioritize permissive, low-cost self-hosting.

## Platform-wide official teacher identity (mandatory)
- Every video generated on NABIL AI, whether initiated by the platform or requested by any teacher, uses the same official NABIL teacher avatar.
- Teachers may choose the lesson, subject, grade, language and teaching content; they do not choose or replace the on-screen teacher identity.
- The avatar identity is global and locked across every scene and every video: same face, apparent age, wardrobe and visual style.
- Do not generate a different teacher for a new video or for an individual scene.
- Reuse the existing repository image `app/static/nabil-profile.jpg` (served by the app as `/static/nabil-profile.jpg`) as the single global NABIL teacher avatar asset. Do not generate or substitute a new face.
- Lip-sync is a required quality target. It must be checked in rendered output; never report it as working until verified.

## Teacher/avatar identity policy
- The only permitted teacher visual mode is the single platform-wide official NABIL avatar, shared by every teacher's videos.
- The same avatar asset/identity, face, apparent age, wardrobe and visual style must remain locked for the whole lesson.
- The avatar is the on-screen teacher and remains present as the lesson progresses; scientific graphics and board writing are supporting layers, not replacements for the teacher.
- Narration must be aligned to the avatar's mouth movement when the selected renderer/avatar pipeline supports it. If true lip-sync is unavailable, use a restrained speaking animation and label the result honestly; never claim verified lip-sync without reviewing the rendered MP4.
- Per-teacher photos, alternate avatars and recorded teacher footage must not replace the official NABIL avatar in platform videos.
- Do not invent the avatar's facial appearance. The approved avatar image/asset must be supplied or selected before final rendering.

## Pedagogical acceptance criteria (hard requirements)
1. One lesson-long narrative, not a set of disconnected scenes/cards.
2. Every concept is verbally bridged from the previous concept.
3. One locked NABIL avatar, classroom, wardrobe, lighting and camera grammar; no identity drift between scenes.
4. Whiteboard state persists; previous useful work stays visible and is connected/annotated.
5. Formula and diagram writing is synchronized to narration and scientifically exact.
6. Camera movement, gestures and demonstrations carry continuity; no repetitive title-card transitions.
7. Examples, checks for understanding and questions happen inside the lesson flow.
8. Final synthesis explains how all concepts fit together.
9. Human teacher footage/avatar and synthetic motion graphics are separate tracks; never claim generated hand-writing/lip-sync is physically real unless verified.
10. Every render must be checked at opening, middle transitions and ending; inspect audio sync, Arabic direction/font shaping, chemistry correctness and mobile readability.

## First benchmark
Create the same short chemistry lesson (Functional Groups) using:
- A: HyperFrames
- B: givemotion
- shared narration, lesson plan, exact formula assets and teacher footage
Compare continuity, readability, scientific accuracy, render time, CPU/RAM, file size and total cost. No paid AI media APIs by default.

## Important implementation boundary
The FastAPI planner endpoint returns a validated lesson plan only. It does not yet launch either renderer or produce MP4. Do not mark rendering as available until an actual MP4 is produced and reviewed.
