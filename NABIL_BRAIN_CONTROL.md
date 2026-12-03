# NABIL Brain Control — Shared Coordination Record

> **Purpose:** A single, public coordination page for the work on the independent NABIL mathematical reasoning engine.  
> **Important:** This file is a work log and task contract. It is **not** the mathematical engine, not a verified source-code release, and not evidence that any capability has passed testing.

## 1. Project identity and repository boundary

- Coordination repository: `nabilakil1974-ship-it/nabil-ai-school` (public).
- This repository was selected to host this coordination file. Its presence here does **not** establish that the mathematical brain source code lives here.
- The mathematical-brain source may currently exist in a separate local/recovery workspace or archive. Its canonical location and complete file inventory are still to be verified.
- Do not confuse this work with `NABIL-Digital-Executive-Agent` or other NABIL projects.

## 2. Mission

Build a real, integrated mathematical reasoning engine capable of solving Lebanese Baccalaureate mathematics/science problems (GS / LS / SE), not a keyword router or a collection of disconnected solvers.

The intended reasoning cycle is:

1. Understand the full question and its mathematical language.
2. Extract givens, unknowns, domains, constraints, and requested results.
3. Identify dependencies between subquestions.
4. Build and execute a dynamic dependency plan (DAG).
5. Select and invoke appropriate mathematical skills/tools.
6. Pass verified intermediate results between dependent steps.
7. Independently verify calculations, transformations, domains, and conclusions.
8. Detect errors, invalidate dependent results, repair the plan, and retry.
9. Produce a complete pedagogical solution with reasoning and explicit final answers.

The long-term input goal includes typed text, images, and documents. Do not prioritize multimodal input ahead of proving the mathematical execution core.

## 3. Current verified status

**No integrated mathematical-brain capability is certified by this file.** The following are leads reported in earlier work and must be inspected before being treated as present or functional:

- A knowledge collection was reported to contain 352 skills, 278 method cards, 662 application conditions, 943 error cards, and 8,324 worked examples.
- Candidate modules mentioned include parsers, domain analysis, state management, registries, planning/DAG execution, verification, repair, memory, and exam running.
- A recovery archive named `nabil_math_brain_recovery_v3.zip` and related Drive artifacts were reported, but their integrity, completeness, and reproducibility have not yet been independently verified here.
- Previous test scores and claims of successful tests are historical reports only until the exact code, test inputs, commands, and raw outputs are reproducible.

Use these labels in all updates:
- **VERIFIED:** reproduced from identified source files and a repeatable test.
- **PARTIAL:** some behavior works, but coverage or integration is incomplete.
- **UNVERIFIED:** reported or inferred, but not independently reproduced.
- **FAILED:** a reproducible test demonstrates failure.

## 4. Immediate priority

Do not start with a full Baccalaureate exam or image-reading pipeline.

First, identify the canonical source and produce a reproducible inventory:
- exact archive/workspace/repository location;
- file tree and module inventory;
- dependency and runtime requirements;
- test files and test commands;
- hashes or another integrity record for the recovery package.

Then test the **mathematical execution core** on small, explicit, text-only problems. The test must show actual intermediate state and execution—not merely a final answer or a hard-coded template.

Only after the execution core is proven should work proceed to skill selection, central planning, dependency memory, independent verification, repair/replanning, pedagogical output, and authentic exam testing.

## 5. Collaboration protocol

### ChatGPT — architecture and independent review
- Define acceptance criteria and test cases.
- Inspect available source and test evidence.
- Review proposed patches and challenge unsupported claims.
- Maintain this file's status and decisions when explicitly authorized.
- Never claim a test passed without seeing reproducible evidence.

### Gemini — independent technical review
- Read this public file and the public source links supplied with a task.
- Review code and reasoning independently.
- Return exact file paths, defects, proposed diffs, test commands, and raw test output where possible.
- Distinguish observed facts from assumptions.
- Do not claim to have modified a repository or run code unless that action actually occurred in its environment.

### Claude / implementation agent
- Implement only a clearly scoped task in an isolated working branch/worktree.
- Report changed files, exact diff/commit, commands run, and unedited test output.
- Do not merge, push to a protected/original branch, or deploy without the owner's explicit approval.

### Owner approval and safety rules
- No destructive changes.
- No replacement of recovery archives or canonical source.
- No commit, push, merge, or deployment unless explicitly approved by the owner for that specific action.
- Prefer isolated branches and reviewable patches.
- Never mix the mathematical brain with the school platform, executive-agent app, or school-directors archive.
- Do not add paid or external runtime dependencies without explicit approval.

## 6. Task update format

Every contributor should report work using this structure:

```text
TASK:
SOURCE / BRANCH / COMMIT:
FILES INSPECTED:
FILES CHANGED:
WHAT WAS ACTUALLY RUN:
COMMANDS:
RAW TEST RESULTS:
STATUS: VERIFIED / PARTIAL / UNVERIFIED / FAILED
KNOWN LIMITATIONS:
NEXT REQUIRED ACTION:
```

A code suggestion is not an implementation. A successful unit test is not proof of full exam-solving ability. A final answer without execution trace is not proof of reasoning.

## 7. Open questions

1. Where is the canonical, complete mathematical-brain source currently stored?
2. Is `nabil_math_brain_recovery_v3.zip` complete and reproducible?
3. Which modules actually exist, and which are missing or disconnected?
4. Can the execution core solve explicit problems with traceable intermediate state?
5. Can the central planner handle dependencies, verification, invalidation, and replanning?

## 8. First task for reviewers

**Do not write new solver code yet.** Review the project identity and available source artifacts. Propose the shortest evidence-based recovery and audit plan that preserves the existing work. Identify exactly what is accessible to you and what is not. Do not infer file contents from filenames or old reports.

---
*This record is intentionally conservative. Update statuses only when supported by source inspection or reproducible test evidence.*
