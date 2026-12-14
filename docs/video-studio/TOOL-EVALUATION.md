# NABIL Video Studio — renderer/tool evaluation

## Current architecture
- The NABIL lesson planner is the source of truth for pedagogy, curriculum, Arabic narration, scientific correctness and continuity.
- HyperFrames is the primary candidate renderer: HTML/CSS/JS timeline to deterministic MP4 (Apache-2.0).
- givemotion is pinned as an optional second HTML-to-video renderer (MIT), for controlled comparison and agent-assisted preview/render workflows.
- Manim Community is a specialist renderer for exact mathematical/scientific diagrams and transformations (MIT); it is not a teacher/avatar generator.
- FFmpeg is the media assembly layer for muxing narration, ambience, teacher footage, captions and rendered animation.

## Duration policy — content first, no preset runtime
- There is no fixed 90-second, 3-minute or other total lesson-duration target.
- Each teaching beat receives a duration estimate from its narration length, board-writing work, examples and student prompts; an explicit duration may override the estimate when justified.
- Total lesson duration is the sum of the complete teaching beats and the final synthesis. Longer lessons are allowed when the subject needs them.
- Never cut narration, remove a worked example, rush formula writing or omit the conclusion merely to hit a target runtime.
- The renderer must keep producing the timeline until all required teaching beats, transitions and the final synthesis are complete. Any technical render limit must be reported as a failure/continuation requirement, never silently treated as lesson completion.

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
  - Alternative timeline/animation authoring tool; do not add a second full runtime until comparative tests justify it.
- Remotion: https://github.com/remotion-dev/remotion
  - Source-available license with commercial conditions; not selected as default because we prioritize permissive, low-cost self-hosting.

## Platform-wide official teacher identity (mandatory)
- Every video generated on NABIL AI, whether initiated by the platform or requested by any teacher, uses the same official NABIL teacher avatar.
- Teachers may choose the lesson, subject, grade, language and teaching content; they do not choose or replace the on-screen teacher identity.
- The avatar identity is global and locked across every scene and every video: same face, apparent age, wardrobe and visual style.
- Do not generate a different teacher for a new video or for an individual scene.
- The approved NABIL AI robot avatar shown in the live assistant interface is the only visual identity allowed. The source asset must be matched to that exact approved image before rendering; do not substitute a human portrait or a merely similar robot image.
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
- shared narration, lesson plan, exact formula assets and approved NABIL avatar
Compare continuity, readability, scientific accuracy, render time, CPU/RAM, file size and total cost. No paid AI media APIs by default.

## Important implementation boundary
The FastAPI planner endpoint returns a validated lesson plan only. It does not yet launch either renderer or produce MP4. Do not mark rendering as available until an actual MP4 is produced and reviewed.


## Added orchestration candidate — nexu-io/html-video
- Upstream: https://github.com/nexu-io/html-video
- Pinned revision: ae9a8cd3a7ec07daaf36d91e5f8ae020f971b631
- License: Apache-2.0; upstream repository search currently returns it for stars:>5000.
- Added as source submodule at `vendor/html-video`; CI recursively checks out the source and builds its workspace.
- Role: orchestration layer above render engines — content graph/storyboard, template manifests/gallery, agent runtime, CLI and a HyperFrames adapter. This is complementary to the existing lesson planner, not a replacement for NABIL's curriculum/content engine.
- The upstream README states HyperFrames is the shipped render adapter; Remotion and Motion Canvas/Revideo/Manim adapters are not yet built. Its own audio narration/music feature uses MiniMax and requires a provider API key. NABIL must not enable that paid path by default.
- Runtime prerequisites upstream: Node.js 20+, pnpm 9+, Chromium/Playwright and FFmpeg. These add deployment size/CPU requirements; the CI build alone does not mean the feature is available on the live platform.
- Integration rule: NABIL's server-side lesson content and approved fixed avatar remain authoritative. Adapt the NABIL lesson plan into the content-graph only after a deterministic mapping test; use its templates selectively, not its generic agent-generated curriculum. Keep audio generation replaceable and cost-gated.
- Acceptance gate: run a no-paid-key build/render test, then attach an already-approved Arabic narration track and the fixed NABIL avatar; inspect a real MP4 for RTL shaping, audio mux, timing, continuity and mobile readability. No "MP4 available" claim until this passes.
