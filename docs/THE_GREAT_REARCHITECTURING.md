# The Great Rearchitecturing

**Status:** Roadmap / decision and implementation checklist  
**Started:** 2026-12-07  
**Baseline:** `main` at `c2405559ee75d4e1e39a78d0b95ff668f53a4ade` (centralized settings)  
**Scope:** MiniMax H3 Director; rewrite in two phases, pre-generation first and post-generation second.

> **Do not port features simply because they exist. Every subsystem needs to earn its place in the new architecture.**

This is a living working document, not a specification to implement all at once. Mark a checklist item complete only when its decision or implementation has actually been reviewed and its required evidence is recorded. Keep unresolved design questions visible. Review and approve each operation individually before proceeding to the next. Preserve the working old pipeline and its acceptance artifacts as a comparison baseline during the rewrite; Git history is the archive, not a reason to carry its implementation forward.

## 0. Why we are doing this

MiniMax Director began with genuinely useful ideas and a small, unreliable local model. Deterministic Python could enforce only so much; many individual failures led to increasingly narrow LLM calls, semantic validators, repair calls, nested retries, predecessor regeneration, and finally whole-pipeline restarts.

Each head of the Hydra solved a specific problem, but collectively they made failures expensive, obscured the source of incorrect output, and created a codebase in which too many components know about too many other components. Consolidating multiple old prompts into one network request reduced request count without removing many of those responsibilities.

The objective is not simply fewer lines of code or fewer requests. It is a predictable pipeline of reliable operations with clear ownership, fewer authorities, and measurable first-pass quality.

### Agreed principles

- [x] Divide the rewrite into **before generation** and **after generation**.
- [x] Evaluate every existing subsystem; no automatic entitlement to survive the rewrite.
- [x] Treat each LLM call as a real coding operation: a defined purpose, explicit inputs, an output contract, test cases, and an observable failure mode.
- [x] Fix operations that do not reliably serve their purpose. Do not attach additional retry loops or tiny LLM calls to compensate for them by default.
- [x] Use Pixel Alchemy Automator (Pixel Alchemy Stew) as the reference for LLM architecture, rather than extending the legacy Director framework.
- [x] Use one UTF-8 text file per named LLM operation, containing both system and user prompts in the same standard format, with explicit runtime placeholders and the complete JSON return contract in the system section.
- [x] Favor positive, constructive LLM instructions: describe the desired behavior and artifact, rather than accumulate prohibitions in response to individual failures.
- [x] Make every operation independently testable and its exact outgoing request inspectable without executing upstream operations or rendering.
- [x] Remove the model-specific formatter subsystem altogether. Do not replace it with another GPT/Mistral/Qwen formatter framework.
- [ ] Agree on the working implementation branch and migration/cutover strategy before modifying runtime code.
- [ ] Approve the exact scope of Phase I and the first operation to implement.

This roadmap does not authorize changes to user-owned runtime prompts, tests, bridge jobs, or other files. Follow the approval and prompt-ownership rules in [PROJECT_NOTES.md](PROJECT_NOTES.md). The design proposals below are not decisions to implement every listed stage unchanged.

---

# Phase I — Before generation

## 1. Current architecture and boundary

There are two separate pre-generation lifecycles:

1. **Project planning (once):** turns the authored story and supplied data into a usable narrative plan and initial world.
2. **Segment direction (repeated):** turns one assigned beat and the current committed world into a complete H3 render job.

The old `minimax.py` is 42,812 lines at the baseline. It mixes planning, direction, retry and recovery, references, state, workflow assembly, rendering, and stitching. The two largest model-specific formatters add roughly another 6,000 lines. Merely moving these functions into separate files would not cure the architectural problem.

```mermaid
flowchart TD
    A[Authored inputs and configuration] --> B[Project planning]
    B --> C[Project plan]
    B --> D[Initial WorldState]
    C --> E[Segment direction]
    D --> E
    E --> F[Render job]
    F --> G[H3 rendering]
    G --> H[Post-generation processing and commit]
    H --> E
```

The seam is a complete **RenderJob**, not an LLM response. The pre-generation half prepares the narrative actions, exact final H3 prompt, required references and conditioning requirements, and a candidate state transition. It does not submit ComfyUI workflows, wait for rendering, or stitch video.

Reference-image and environment-reference generation are real rendering operations too. Planning describes these dependencies; the rendering side resolves or generates them. Prompt-only mode must not need ComfyUI or live reference media to produce its planned jobs.

### Boundary checklist

- [ ] Inventory the active normal execution path from source loading to render submission.
- [ ] Map the old entry points for fresh, existing-plan, prompt-only, saved-prompt, resume and repair workflows.
- [ ] Separate one-time project planning from repeated segment direction.
- [ ] Define the RenderJob interface and reference-job dependency model.
- [ ] Preserve one-GPU operation: plan/save prompts with the LLM loaded; render later without it.
- [ ] Keep the render/continuity implementation out of scope while building Phase I, except for the agreed handoff adapter.

## 2. Current LLM call inventory

This inventory is the active ordinary fresh-generation path at the baseline, not a count of every historical helper in the repository. Old macro-arc planners, source-span variants, legacy continuity calls, and standalone validators remain in the code but are not all dispatched on this path.

### Project planning

| Order | Purpose | Current responsibility | Frequency |
| --- | --- | --- | --- |
| 1 | character_canon | Extract character identity, age, gender, clothing and additional facts | Once |
| 2 | story_expansion | Expand summary into film-ready continuous prose | Once |
| 3 | story_to_beats | Divide expanded story into the requested number of beats | Once |
| 4 | beat_audit | Story, state, completion, coherence and persistent-state extraction | Per beat |
| 5 | character_details | Canonical attire and opening-scene presence | Once (if cast exists) |
| 6 | environment_architect | Broad/starting location, static setting, spatial refinement, structured setting | Once |

### Segment direction

| Order | Purpose | Current responsibility | Frequency |
| --- | --- | --- | --- |
| 1 | segment_preparation | Discover identities, wardrobes, persistent props | Per segment |
| 2 | director_raw_scene_creative | Stage visible actions and dialogue | Per segment |
| 3 | director_technical_refinement | Timing, camera instructions, pronoun edits | Per segment |
| 4 | director_scene_audit | Physical, prop and timing verdicts, subject resolution, event extraction | Per segment |
| 5 | director_audio | Soundscape and optional non-diegetic music | Per segment |

The happy path is approximately **5 + 6N requests** for N segments, assuming a nonempty cast, uncached planning, and no retries. This deliberately excludes formatting repairs, candidate regeneration, predecessor regeneration, repeats of a failed stage, process-level recovery, vision calls, and media-generation requests. The happy-path count **is not the actual production cost**.

### Inventory checklist

- [ ] Reconcile this inventory with the current branch before implementation.
- [ ] Enumerate every indirect LLM dispatch, including JSON repair, audit/repair and legacy paths that may still be reachable.
- [ ] Map every operation's actual input, output, downstream consumer, persisted artifact and state mutation.
- [ ] Trace a real failed run from first failure to its final outcome; count every physical inference request.
- [ ] Identify all nested retry/backstep/restart paths and identify the exact artifacts they invalidate.
- [ ] Classify each legacy operation as KEEP, MERGE, REPLACE, DELETE or DEFER, with a reason and evidence. Do not port an operation simply to preserve an old test.

## 3. Decide what each operation is for

The sequence below is the **proposed** Phase I stage list. Review the contracts and validate the stages independently, one at a time. Merging operations is permitted only when the result is a coherent operation with a testable purpose, not a collection of historical prompts in a single envelope.

### 3.1 Project planning — once per project

#### P1 — Story expansion (implemented; calibration pending)

- Input: authored story/summary, authored subject/canon constraints, total duration, and segment-count intent.
- Output: film-ready continuous prose that preserves explicit source events and outcomes; invent plausible connective detail only where the author leaves room.
- Consumer: beat planning and later world initialization.
- No character extraction, beat segmentation, physical-state simulation, or camera formatting in this pass.
- **Implemented 2026-12-08:** `narrative_planning.py` emits exactly one request from `prompts/story_expansion.txt`, with the JSON contract `{"story": "..."}` in the system message. Authored Subjects, canonical data, duration/count and beat constraints are explicit inputs. Accepted `expanded_story.txt` is source/prompt-hash bound; P2 failure does not invalidate it. `--skip-story-expansion` explicitly treats the authored story as final prose.

Checklist:
- [ ] Define what makes a story expansion correct, including explicit ending, event ordering, and permissible inventions.
- [x] Explicit bypass: `--skip-story-expansion` uses the authored story as final prose.
- [x] Implement initial input/output contract and single-file prompt; local semantic acceptance remains pending.
- [ ] Calibrate in isolation against short/sparse and detailed stories, including the original tavern fixture.
- [x] Save and reuse an accepted expanded story; verified P2 failure does not repeat P1.
- [ ] Approve P1 before proceeding.

#### P2 — Beat planning (implemented; calibration pending)

- Input: authoritative source, working story, durations/count, authored beat constraints.
- Output: ordered beat records, with stable IDs, source responsibilities and a clear endpoint/boundary for each clip.
- Consumer: narrative review and Director.
- Python owns count, indexing, allocation arithmetic and source-span integrity where possible. The LLM owns interpreting the story and arranging meaningful visible events.
- A beat is a narrative assignment, not a fully directed scene or a simulated world-state transaction.
- **Implemented 2026-12-08:** one `story_to_beats` request using accepted prose and authored constraints, returning exactly `{"beats":[{"beat_number":1,"beat_text":"..."}]}`. The beat text owns its assignment and endpoint; separate generated source-span data and predicted state were not justified for the current runtime. Python checks the count, exact schema and ordering, single-line text, literal beat constraints/exclusions. No per-beat audits or repairs. The accepted `beats.txt` has a hash sidecar for reuse; the old arc is only a deterministic compatibility projection, with no second semantic authority. Explicit existing-beat mode remains available.

Checklist:
- [x] Specify initial minimum beat record fields: consecutive integer ID and executable beat text; separate source spans deferred.
- [ ] Ensure the final beat owns the original story's ending; preserve individual participants, event order and distinct outcomes.
- [x] Require exactly the requested beats, with deterministic ordering and structural checks.
- [ ] Decide how to ingest manually supplied beats and source assignments.
- [ ] Approve contract/prompt and demonstrate first-pass beat-plan quality independently.
- [x] Eliminate LLM-generated macro-arc and per-beat validation/state extraction from the active path; retain a deterministic arc adapter until downstream cutover.
- [ ] Approve P2.

Independent testing (using the existing project input files):
- Preview P1: `python narrative_planning.py p1 --count 6 --clip-seconds 8`
- Execute P1 with `--output expanded_story.txt` (or an explicit test path).
- Preview P2: `python narrative_planning.py p2 --count 6 --clip-seconds 8`
- Execute P2 independently with `--output beat_plan_test.json` (optional `--expanded-story PATH`).
- Test P1 → P2 → P4 without ComfyUI: `python minimax.py --generate-beats 6 8 --new`. After a failed P2 response, rerun without `--new` to reuse P1. Normal prompt generation also reuses both accepted planning artifacts.

#### P3 — Narrative review (redesign; earn its place)

The legacy beat audit performed narrative and physical reasoning and built a second predicted state system. It is now disconnected from the normal P2 path. P3 remains deferred until local-model P2 evidence establishes a need. Proposed replacement: review the complete narrative plan, or a bounded meaningful portion for long stories. Evaluate actual source fidelity, omitted or duplicated events, misleading transitions, and beat-boundary feasibility. Do not validate every possible physical interpretation of a one-sentence assignment.

Checklist:
- [ ] Establish which genuine narrative failures P2 still produces after calibration.
- [ ] Determine whether a review operation is needed at all; use evidence rather than inertia.
- [ ] Where needed, evaluate evidence-based, severity-classified findings rather than arbitrary ratings or binary rejection of minor issues.
- [ ] If needed, design one concise review result with specific affected beat IDs and evidence of defects.
- [ ] Reject cosmetic or speculative findings as blockers; Python handles structural invariants.
- [ ] Define how the user can inspect/correct a defective plan without regenerating accepted upstream artifacts.
- [ ] Remove per-beat semantic validation and planning-only persistent-state extraction if replacement meets the acceptance bar.
- [ ] Approve P3 or record a deliberate decision to omit it.

#### P4 — Character initialization (merge canon and details)

Previously, character_canon ran before expansion and character_details later repeated clothing and opening presence extraction. **Implemented first-pass replacement (2026-12-08):** one `character_initialization` operation after the accepted beats, with authored source, Subjects, additional canonical data, expanded story and beats as inputs. See `prompts/character_initialization.txt` for the entire wire contract and `character_initialization.py` for its independently testable builder, parser and checkpoint.

The accepted artifact uses the existing `character_canon.json` filename with version 4; it retains the downstream flat canon fields and adds opening-presence records for the cast. Input/prompt hash matching permits exact-input reuse. The old canon/details functions remain historical helpers, no longer called by normal project startup. Existing WorldState seed interfaces and earlier planning prompts are unchanged. An invalid/truncated reply fails once and stops the runtime supervisor instead of triggering content repair, a backstep or a restart.

To inspect P4 alone, run `python character_initialization.py` from the project directory. To run it once on the local host using the same inputs and prompt, use `python character_initialization.py --output character_initialization_test.json`. Optional input-path arguments are listed by `--help`. This does not run the earlier planning stages or ComfyUI. **Local-model semantic calibration and user acceptance are pending.**

Checklist:
- [x] Determine the initial canonical character schema: identity, visual description, applicable clothing, explicit additional facts, initial presence/location/state.
- [ ] Keep user-defined identities and pictures immutable; distinguish explicit and generated facts.
- [x] Distinguish present before Beat 1, entering during Beat 1, absent and unknown. (Contract and deterministic validation; local-model calibration pending.)
- [ ] Establish consistent initial appearance and attire without inventing conflicts.
- [ ] Decide how unnamed functional participants and genuinely new subjects receive stable identities.
- [x] Ensure Python assigns IDs and owns registration; the LLM supplies semantic facts (existing WorldState registration boundary).
- [ ] Test against returning characters, crowds, unnamed roles, and sources with no defined subjects.
- [ ] Approve P4 after local-model acceptance; remove obsolete standalone legacy helpers. Normal startup no longer dispatches the old canon/details calls.

#### P5 — Environment initialization (keep concept; replace internals)

**Implemented first-pass replacement (2026-12-08):** one `environment_architect` call using the authored story, Subjects, additional canonical data, accepted expanded story, beats and visual style. The version-5 wire contract in `prompts/environment_architect.txt` retains the location's approximate size, appearance and circulation, but each important item now requires only a name, concise natural-language description (combining appearance, scale and relative placement) and kind, with optional relevant capabilities. Python validates required fields, duplicate names and WorldState classifications without requiring numerical measurements, then derives the same natural-language map for H3 and the Director. Mounted objects and obstacle access are described relative to named landmarks. The environment is frozen before Beat 1; beats provide character arrival and spatial needs only, not later environmental changes. Exact coordinates, bounding-box collision validation and pathfinding were removed: their precision is not transferable to H3. Physical consistency still requires model adherence and visual review. No intermediate location prose, additional LLM repair call or backstep is required.

The accepted map is saved as `data/environment_canon.json` and reused for exact input/prompt matches. Preview P5 alone with `python environment_initialization.py`; execute once with `python environment_initialization.py --output data/environment_canon.json`. This does not run P1–P4 or ComfyUI. Multi-location maps and live spatial/visual acceptance remain future work.

Checklist:
- [ ] Identify the exact fields needed by initial WorldState, the Director and location-reference generation.
- [ ] Distinguish static fixtures from movable props, persistent locations from current camera framing, and known constraints from unspecified detail.
- [ ] Decide how multiple locations and returning locations are addressed without fabricating a complete spatial simulation.
- [ ] Establish opening setting and the character-free location reference description from one coherent representation.
- [ ] Preserve a limited set of actionable spatial relationships where they demonstrably matter.
- [ ] Eliminate intermediate prose representations and extractors that have no distinct consumer.
- [ ] Approve P5 and verify reproducible initial WorldState construction from accepted planning artifacts.

### 3.2 Segment direction — once per segment

#### D0 — Entity resolution (make conditional)

Prefer resolving characters, locations, wardrobes, props and references using the accepted project plan and committed WorldState. Discovery is justified only when the information actually cannot be resolved from those inputs. An identity's existence does not imply physical presence.

- [ ] Define deterministic lookup and register-once behavior.
- [ ] Prove that an ordinary segment with already-known entities needs no discovery LLM call.
- [ ] Test introducing genuinely new entities without assigning IDs in the LLM or duplicating existing entities.
- [ ] If semantic extraction is needed, agree its exact trigger, narrow responsibility and output contract; do not make it a mandatory per-segment step.
- [ ] Approve D0.

#### D1 — Creative direction (retain responsibility; test consolidation)

This is the creative heart of the application. Convert the current beat, localized source context and committed opening state into concrete visible actions and dialogue. Focus the request on the intended cinematic performance and the smallest useful context.

**Independent calibration implementation:** `director_h3.py` and `prompts/director_h3.txt` issue one request returning the four creative H3 sections (retention analysis, detailed description, soundscape, music). Python verifies the schema, timestamps, duration and supplied reference identifiers, constructs subject definitions from the canonical cast and reference registry using visible names in the shot description, then formats the five-section prompt without a second inference. Preview using `python director_h3.py --beat 1 --duration 8`; execute with `--output data/director_test.txt` and optional `--characters PATH` for a standalone P4 checkpoint. D0 is not a separate request in this test. The independent sequential D1/D3 calibration runner is implemented (see D3); the existing live segment pipeline remains separate pending acceptance and cutover.

**Pixel Alchemy comparison:** its H3 generation operation already produces a complete timed scene with camera direction, dialogue, soundscape and music. Before locking in separate D1, D2 and D4 requests, calibrate a complete-scene operation using representative Director segment inputs and compare it with the split approach. Multi-segment continuity, timing/overlap, immutable source responsibilities and state changes are the additional Director requirements. Retain the responsibilities, not necessarily separate LLM calls.

- [ ] Define the smallest sufficient context, including the current assignment, required characters/props, opening state, and next boundary where useful.
- [ ] Decide whether to represent RAW internally as structured action records rather than parse arbitrary scene prose (illustrative design, not yet approved).
- [ ] Preserve creative latitude, story facts, explicit dialogue where required, causal order, visible movement and physical plausibility.
- [ ] Define speaker/identity handling; prefer unambiguous names or approved references over downstream pronoun-repair machinery.
- [ ] Test actual local-model RAW quality in isolation before layering on timing or review.
- [ ] Compare a single complete-scene operation (creative action, timing/camera, audio) with separate operations on identical inputs. Measure first-pass semantics, contract adherence, final prompt quality and actual request cost. Keep separate calls only where they demonstrably improve results.
- [ ] Approve D1.

#### D2 — Technical direction (required capability; separate call only if justified)

Timing and camera direction are required capabilities, not necessarily a distinct LLM operation. If D1 can reliably produce complete timed scenes, validate the annotations in Python and omit the separate call. If a separate operation earns its place, preserve creative actions verbatim while adding technical annotations. The final H3 syntax is the responsibility of deterministic assembly, not a model-specific prose formatter.

- [ ] Decide which timing decisions genuinely require semantic judgment and which Python can calculate.
- [ ] Specify timing and camera annotations keyed to immutable action IDs, if action records are adopted.
- [ ] Validate monotonic timestamps, duration limits, references and action preservation in Python.
- [ ] Preserve H3 continuation/overlap offset requirements and meaningful camera continuity.
- [ ] Eliminate elaborate pronoun-edit protocols if D1 reliably produces unambiguous identity references.
- [ ] Demonstrate that technical direction does not rewrite dialogue or actions.
- [ ] Approve D2 as a separate operation or record its absorption into D1.

#### D3 — Cinematic validation and advisory visual continuity (current calibration)

The earlier proposal to simulate physical StateActions and dry-run them through the canonical WorldState reducer was implemented experimentally and superseded for the D1/D3 calibration path on 2026-12-09. The current operation evaluates the immutable H3 scene against the assigned beat and opening facts, and extracts advisory closing-state continuity rather than simulating every physical interaction. The legacy reducer remains a separate production subsystem; production cutover is not yet established.

**Current one-call contract:** `prompts/director_h3_validation.txt` and `director_h3_validation.py` use `valid`, `issues` and `continuity`. Rejections require actionable issue types, evidence and corrections. Accepted continuity facts are merged into the simple calibration snapshot (characters, objects, environment_changes); malformed facts generate warnings and preserve prior facts rather than invalidate the scene. The standalone CLI retains `--preview`, `--prompt`, and `--opening-state` (required after Beat 1), and writes a report without committing production state.

**Sequential calibration:** `python director_sequence.py --duration 8 --output-dir data/director_sequence_simple` consumes accepted P4/P5 artifacts and beats; it saves accepted H3 prompts, validation reports, closing snapshots and an input-fingerprinted resume checkpoint. The current default is three attempts per beat, with explicit corrective feedback for D1 failures or cinematic rejections. An opening-state conflict or unavailable D3 verdict stops rather than regenerating the scene. Advisory continuity warnings alone do not cause retries. This runner does not render or replace the production segment pipeline.

- [ ] Enumerate the physical and semantic checks that are backed by real failures.
- [ ] Remove checks that duplicate the beat-plan review or deterministic validation.
- [ ] Evaluate the smallest scene-review and advisory continuity contract; split responsibilities only where isolation is demonstrably beneficial.
- [ ] Verify identity, presence, location/support, wardrobe and relevant prop ownership/transfer where applicable; do not simulate incidental actions unnecessarily.
- [ ] Return actionable evidence, not a vague invalid verdict.
- [ ] Evaluate Pixel Alchemy's severity/repair findings contract for semantic review; distinguish hard Python invariants and consequential defects from advisory, unobservable or harmless findings. Approve the relevant categories and handling before implementation.
- [ ] Keep accepted RAW immutable; no validator rewriting the scene in place.
- [ ] Prove a rejected candidate cannot mutate committed state.
- [ ] Verify accepted continuity updates preserve unchanged facts and off-camera persistence; keep the legacy reducer proposal separate from this calibration contract.
- [ ] Approve D3.

#### D4 — Audio direction (required capability; separate call only if justified)

Create soundscape and non-diegetic music as distinct output fields/semantic responsibilities. Pixel Alchemy generates both alongside the shooting script; test including them within D1 before requiring a separate audio request. Preserve established audio continuity where applicable. If audio is a separate operation, audio failure must not regenerate already valid creative RAW or invalidate unrelated scene content.

- [ ] Establish what audio information H3 needs and what the no-music option bypasses.
- [ ] Decide whether the existing combined audio operation is sufficient or needs simplification.
- [ ] Agree on how missing or invalid audio is reported and handled without hidden recovery or rewriting the scene.
- [ ] Test dialogue preservation, continuing ambience, music disabled and intentional silence.
- [ ] Approve D4 as a separate operation or record its absorption into D1.

#### D5 — Deterministic H3 assembly and references (not an LLM call)

- [ ] Define one H3 prompt builder consuming approved scene, technical and audio artifacts plus reference bindings.
- [ ] Preserve actions, dialogue, canonical identities, timing, and subject/picture binding semantics.
- [ ] Reuse valid reference assets by stable identity and applicable appearance/wardrobe version; describe missing dependencies for rendering.
- [ ] Preserve working location reference, character reference, native H3 Guide overlap, and refresh/append conditioning contracts. Verify their necessity and current mechanics rather than blindly rewriting them.
- [ ] Validate the final prompt and produce a complete RenderJob without calling another LLM.
- [ ] Remove GPT, Mistral and Qwen formatters, formatter base, formatter selection, and all dependent parsing/normalization/compatibility machinery that is not needed by the new contracts. Retain only independently justified deterministic H3 assembly logic, relocated into its proper domain.
- [ ] Demonstrate identical assembly for equivalent valid stage outputs regardless of model/provider.
- [ ] Approve D5.

## 4. Architectural debt to remove

### A. Multiple authorities

Only authored inputs have narrative authority. Once accepted, a project plan allocates that narrative to segments; WorldState is the single Python-owned runtime physical authority, subordinate to authored facts. Generated observations, references, summaries and histories are artifacts/evidence, not shadow state systems.

- [ ] Define the authority and lifecycle of each field before implementing it.
- [ ] Inventory old story arc, beat canonical state, character canon, subject registry, prop ledger, location state and continuity-state paths.
- [ ] Retain an immutable character/location definition where useful, but avoid maintaining parallel mutable copies of the same fact.
- [ ] Remove separate macro-arc and planning-state simulation if superseded by source-owned beat records.
- [ ] Remove legacy continuity and ledger writers, including empty compatibility dictionaries once no required consumer remains.
- [ ] Reuse or simplify the tested WorldState reducer rather than inventing another simulation framework.
- [ ] Preserve unknown versus absent, authored/generated provenance, stable entity IDs and transactional commit boundaries.

### B. Retry Hydra

The baseline has recovery at the transport, parser, stage, validator/repair, predecessor and main-loop levels. In particular, the stage recovery coordinator and top-level main loop permit unbounded repeats. These mechanisms can hide persistent prompt defects or Python bugs and discard valid work.

The new default policy is **fail visibly at the responsible operation, retain the evidence and accepted inputs, fix the operation, and rerun it in isolation**.

| Failure type | Architectural response |
| --- | --- |
| Transient transport interruption | At most one centrally configured bounded transport policy, if justified; count every attempt |
| Invalid JSON, schema or truncated response | Reject the operation and capture exact request/response/error; fix the contract, budget, instructions, or model |
| Semantically wrong response | Diagnose first incorrect artifact; fix responsible operation and retest |
| Validly parsed but genuine narrative/scene defect | Explicit, scoped correction only if an approved repair operation has earned its place; no hidden loop |
| Python exception, invalid config or missing prerequisite | Fail fast; not an LLM failure |
| Interrupted run | Explicit resume from the last accepted checkpoint, not automatic predecessor regeneration |

No default automatic semantic retries. No unbounded loops. No parser-triggered LLM fixups. No nested retry budgets or broad catch-all restarting the pipeline. A future genuinely justified content repair or quality iteration is a separately approved, tested operation with a single explicit budget and an observable purpose.

- [ ] Remove automatic predecessor regeneration and whole-pipeline restart behavior from the replacement.
- [ ] Separate infrastructure failure, contract failure, semantic failure, programming failure and user cancellation.
- [ ] Write a single failure policy, including total physical request budget and unique run/stage/attempt identity.
- [ ] Preserve every request and failed response in the operation's diagnostic artifacts.
- [ ] Verify malformed responses and Python exceptions cannot spawn further logical LLM calls.
- [ ] Ensure a failed operation never commits or deletes a previously accepted artifact.
- [ ] Provide explicit rerun/resume at the failed stage; invalidate downstream artifacts only when their actual accepted inputs change.
- [ ] Make all remaining retries/repairs visible, finite, separately countable and individually justified.

### C. Faux consolidation and prompt bloat

Combining old tasks into one request does not remove their cognitive load or code. Each stage needs an original, coherent purpose, not a collection of prompt fragments, overridden response rules, and implicit dependencies.

- [ ] Inventory prompts, their dynamic inputs, and the exact return contract actually sent.
- [ ] Remove duplicated instructions, needless context, and contradictory owners through individual approved prompt changes.
- [ ] Implement the agreed universal file convention in section 5: one explicit, readable, user-owned SYSTEM/USER text template per operation, with no embedded Python prompt instructions.
- [ ] Review prompt language for positive target behavior and concise success criteria; remove redundant negative rules while preserving explicit authored constraints and genuinely necessary prohibitions.
- [ ] Include the exact JSON keys, types and shapes in the actual system message for every JSON-returning call.
- [ ] Keep schema validation local in Python; do not send API response_format or maintain a host-constrained-decoding fallback.
- [ ] Verify stage-specific sampling/reasoning settings and context/output limits are explicit and configurable.
- [ ] Do not add an always-on extractor or reviewer without a specific observed problem and a review of simpler alternatives.

### D. Reverse-engineering model prose and formatter scaffolding

The application should not use enormous model-specific parsers to infer data that its own operations could explicitly return. Respect creative text as text; use structured contracts for machine-readable boundaries.

- [ ] Define shared JSON parsing and schema validation once; reject invalid output rather than silently salvage fragments or fabricate missing values.
- [ ] Decide and approve all free-text-to-JSON contract changes individually.
- [ ] Separate machine-readable data from prose, including dialogue and descriptions.
- [ ] Use Python for IDs, counts, ordering, arithmetic, structural checks, deterministic assembly and state transitions.
- [ ] Eliminate model-specific formatter classes, formatter configuration, old response-formatting methods, fixtures and compatibility code once replacement is verified. Provider adapters may handle transport mechanics only, not domain-level output re-interpretation.

## 5. Proposed architecture: explicit operations and artifacts

### LLM operation pattern — Pixel Alchemy Stew

Use [Pixel Alchemy Automator](https://github.com/blanchetteje-hub/pixel_alchemy_automator) as the architectural reference. Its calibrated character-mode calls have demonstrated a useful separation of authored prompts, operation inputs, output contracts, deterministic evaluation, provider communication, and diagnostic history. The following was established by reviewing the actual source and prompt files on 2026-12-07, not just the README.

| Pixel Alchemy reference | What Director should adopt |
| --- | --- |
| [prompts/](https://github.com/blanchetteje-hub/pixel_alchemy_automator/tree/main/prompts) | One readable text file per named operation; role boundaries, instructions and data placeholders together |
| [calibrated_prompts.py](https://github.com/blanchetteje-hub/pixel_alchemy_automator/blob/main/pixel_alchemy/calibrated_prompts.py) | Template loading and explicit context substitution; authored text is the instruction authority |
| [strata.py](https://github.com/blanchetteje-hub/pixel_alchemy_automator/blob/main/pixel_alchemy/strata.py) | Named domain operations with explicit inputs; shared request client; purpose-specific sampling; exact request/response history |
| [codex_schemas.py](https://github.com/blanchetteje-hub/pixel_alchemy_automator/blob/main/pixel_alchemy/codex_schemas.py) and [llm_contract.py](https://github.com/blanchetteje-hub/pixel_alchemy_automator/blob/main/pixel_alchemy/llm_contract.py) | Shared, provider-independent output contracts and deterministic validation |
| [severity.py](https://github.com/blanchetteje-hub/pixel_alchemy_automator/blob/main/pixel_alchemy/severity.py) | Model reports specific categorical defects; Python computes disposition and any scores |
| [engine.py](https://github.com/blanchetteje-hub/pixel_alchemy_automator/blob/main/pixel_alchemy/engine.py) | Application owns sequencing and decisions; LLM functions return artifacts/findings rather than orchestrating the pipeline |
| [tools/assemble_manual_prompt.py](https://github.com/blanchetteje-hub/pixel_alchemy_automator/blob/main/tools/assemble_manual_prompt.py) | Capture exactly what an operation sends to the model without dispatching it |

The calibrated core stages (story_concept, story_validation, story_repair, h3_prompt_generation, h3_prompt_validation, h3_prompt_repair, video_validation) are the most useful examples. They are not requirements to reproduce the same calls in Director: a short standalone episode differs from a multi-segment film. Pixel Alchemy also retains stage aliases, legacy system-only prompts, compatibility adapters, parser accommodations, retry decorators and provider/schema fallbacks. **Do not import these historical accommodations.** Director should use the cleaner pattern universally from the beginning.

A stage is an operation, analogous to a function with a defined signature and expected behavior:

| Contract component | Requirement |
| --- | --- |
| Purpose | One clearly named semantic job; known consumer |
| Input | Explicit, typed data and immutable source/artifact versions |
| System prompt | Inspectable, user-approved instructions and JSON return shape |
| User prompt | Only necessary runtime context |
| Settings | Explicit stage profile; record actual model, sampling, context and output budget |
| Output | Single documented contract, validated in Python |
| Failure | Explicit typed failure with original request, raw reply and diagnostic |
| Success | Accepted artifact with provenance; independently reproducible |
| Tests | Contract tests, real-model calibration fixtures and downstream integration tests |

The operation does not call other LLM operations, restart the pipeline, or quietly repair its own answer. The orchestration layer invokes it once and handles the result. A validator performing necessary semantic reasoning is itself a logical operation; it must justify its existence in the same way as a writer.

### Universal prompt-file standard (agreed)

Every LLM call — creative, extraction, validation, repair if approved, and future vision calls — uses a single UTF-8 `prompts/<operation>.txt` file with the same two role delimiters as Pixel Alchemy. This is a file-format illustration, not a runtime prompt:

```text
=== SYSTEM ===
[Role, desired behavior, exact JSON return keys/types/shape]

=== USER ===
[Task instructions]

STORY
{{STORY}}

DURATION
{{DURATION}}
```

- One canonical operation name identifies its template, contract, settings profile, logs and saved artifacts. Avoid alias-based dispatch and separate prompt conventions for different model families.
- The SYSTEM section defines the role, success criteria and complete JSON response shape, including arrays, enum values, required keys and the no-findings response where applicable. The USER section presents the task and clearly labeled runtime context. Both sections may contain explicitly declared named placeholders.
- All static LLM-facing instructions live in the user-owned text file. Python supplies only the operation's data via placeholder substitution; no hidden instruction concatenation, system suffixes, benchmark rules, correction text or fallback prompts outside the template.
- Substitute placeholders in one pass from an explicit context mapping. Fail before dispatch if the file is missing, malformed, or a required placeholder lacks a value. Inserted source text is data, not another template to recursively expand. Keep JSON braces and content intact.
- Use one shared loader; a missing template is a configuration error, not permission to build a prompt from a Python fallback. Any optional dynamic context has explicit, testable semantics.
- The JSON contract visible to the model and Python's validation schema must agree. Treat schema/prompt changes as one reviewed contract change; test their synchronization. Parse and validate in Python; no API response_format negotiation, automatic fragment salvage, or model-specific formatter.

### How to write prompts: describe the target, not the failure history (agreed)

The preferred instructional pattern is positive and constructive: explain what a successful result looks like and how the LLM should approach the operation. Historically, repeated negative restrictions added after individual model mistakes made Director's prompts contradictory and cognitively expensive. Apply the lessons from both LLM and diffusion-model prompt design.

- Define the task in the affirmative: preserve event order; describe visible actions and their consequences; identify characters by stable names; establish the initial composition before describing timed changes.
- Describe which facts belong in each field and what constitutes a useful result. Prefer compact, concrete wording and relevant context over repeated boilerplate, lengthy exception lists or speculative rules.
- Preserve authored facts and truly necessary constraints. Positive-first writing is not an excuse to remove essential restrictions, output-contract requirements, or explicit source constraints. Where deterministically enforceable, validate those constraints in Python.
- When a real failure occurs, inspect the exact request and response. Fix ambiguous inputs, authority conflicts, contract design, excessive task scope, or the actual instructions (with approval). Resist appending a new prohibition or new precision LLM call for every symptom.
- Use neutral schema/type examples where needed, particularly for validators; avoid anchoring reviews to an invented passing score or teaching a benchmark-specific narrative answer.

### Output design: artifact writers, reviewers, and deterministic application decisions

Pixel Alchemy's story writer and repair return the same seven-field storyboard shape, so either accepted output is directly consumable. H3 generation returns title, prompt and concept_summary. The pre-render and video reviewers return a JSON array of severity/repair findings (empty array when there are no findings), rather than a model-generated numerical score. Story validation additionally reports independent theme-rule findings.

Adopt those patterns, not the literal episode schemas:

- A writer returns the complete usable artifact it owns; an approved repair returns an equivalent artifact conforming to the same domain contract. No legacy adapters to invent redundant fields or normalize obsolete result shapes. Additional repair diagnostics can be recorded separately if actually needed.
- A reviewer evaluates the supplied artifact and reports evidence-based, actionable defects; it does not rewrite it. The approved narrative is a comparison authority, not evidence that the screenplay or footage actually depicts an event.
- Python enforces non-negotiable machine-checkable invariants, calculates any scores/weights, and owns acceptance, state transitions and whether further action is justified.
- Evaluate severity-based findings for Director (not yet an approved scoring policy). Pixel Alchemy uses SEVERE/MAJOR/MINOR with default defect weights 6/3/1, and log-only INCONSEQUENTIAL, UNVERIFIABLE and FLAGGED_FOR_MOTION. Decide whether those labels suit each Director review and separate pre-render from post-render observability. Do not permit a low aggregate score to override a hard state or source-authority violation. Minor or unobservable findings should not trigger unnecessary scene regeneration. The LLM should report specific defects, not predict actual pixels before rendering or fabricate observations.
- A repair, if separately justified and approved, is an explicit operation using the original artifact plus exact relevant findings, with a finite policy. Preserve what already works; prefer simpler corrections. A broken prompt or output contract is not grounds for a content-repair loop.

### Operation isolation and diagnosis

Replicate Pixel Alchemy's ability to assemble an exact request without calling the model, and extend it with a single-operation execution interface. Proposed CLI/tool syntax will be finalized before implementation; no commands are claimed to exist yet.

- Assemble a named operation with captured fixture/runtime input and export the actual system text, user text, image references where applicable, schema and settings without LLM dispatch, upstream execution or ComfyUI.
- Execute a named operation with the same saved inputs using the exact same assembly and validation path as production. Capture success or failure and its raw response; no substitute debugging-only prompt. Retest that operation alone after an authorized change.
- Log each physical inference request with a run/job/operation/request ID, attempt, provider/model, exact system and user messages, template/input version or hash, sampling/seed, token and reasoning budgets, image references, elapsed time, finish reason, raw output, parsed output or precise error, and available token usage. Do not log credentials or unnecessary inline image bytes. Distinguish the actual final H3 submission text from intermediate LLM output.
- Keep machine-readable JSONL history and an easily inspected human-readable text view, as Pixel Alchemy does. Preserve the failed evidence; neither a parser nor a later operation should silently overwrite it.

### Proposed data boundaries

- **ProjectInputs:** original story, authored subjects/references/canon, instructions and generation configuration.
- **ProjectPlan:** accepted expanded story (or bypass provenance), ordered beat assignments, initial character/environment definitions, and any accepted review findings.
- **WorldState:** committed, Python-owned runtime state; current entities, positions/presence, supported prop/wardrobe facts and stable IDs.
- **SegmentContext:** current beat/source responsibilities, opening WorldState snapshot, necessary continuity/reference/audio context, duration and conditioning intent.
- **DirectedScene:** accepted creative actions/dialogue and technical annotations, with a candidate state transition and audio data.
- **RenderJob:** final H3 prompt, segment ID, duration, conditioning/guide requirements, reference dependencies and bindings, generation settings, opening-state identity, proposed state actions, artifact provenance.
- **RenderResult** (Phase II contract): video/media artifacts, actual workflow/seed, render outcome, observations and diagnostics.

These names are provisional. Use the smallest set of types the actual operations need rather than a generalized framework.

### Architecture checklist

- [ ] Agree on exact input/output contracts; avoid redundant representations and passing the entire global state into every operation.
- [ ] Implement a small shared LLM client and local contract validation layer.
- [ ] Implement the universal template loader and enforce the same SYSTEM/USER file format for all operations, including future ones; test missing/malformed files, missing placeholders and nonrecursive data insertion.
- [ ] Add contract-sync tests for exact JSON keys/types/enums, valid empty arrays where appropriate, and rejection of malformed or truncated responses; no model-specific adapters or host schema fallback.
- [ ] Implement concise positive-first prompt review as part of each operation's authoring and approval gate.
- [ ] Evaluate severity-based review with actual Director failures and deterministic acceptance; keep hard invariants separate from advisory findings.
- [ ] Implement an exact prompt-assembly/export command and a single-operation runner with fixture input, raw response, validation result and accepted artifact, both sharing the production path.
- [ ] Implement shared request history in JSONL and readable text; prove failed calls are fully diagnosable and physical inference attempts individually accountable.
- [ ] Verify stage settings and model/provider adapters affect only dispatch parameters, not domain instructions or output contracts.
- [ ] Make stage execution independent of ComfyUI and of running the full pipeline.
- [ ] Record input hashes/config/version and give every artifact a clear owner; resume only from compatible accepted artifacts.
- [ ] Preserve accepted scene content through deterministic H3 assembly.
- [ ] Confirm WorldState cannot advance until the appropriate checkpoint/commit boundary.
- [ ] Verify a saved RenderJob can be consumed without invoking an LLM.

## 6. Proposed code organization

Illustrative package layout; agree on the smallest practical structure before implementing. Do not merely move the 42,812-line script into multiple files. Each new module should have a demonstrable responsibility.

```text
minimax_director/
    planning/
        expansion.py
        beats.py
        characters.py
        environment.py
    direction/
        creative.py
        technical.py
        audit.py
        audio.py
    state/
        models.py
        registry.py
        reducer.py
    h3/
        prompt_builder.py
        references.py
    llm/
        client.py
        templates.py
        contracts.py
        history.py
    generation/
        comfyui.py
        workflows.py
        continuity.py
        stitching.py
    pipeline.py
    checkpoint.py
    main.py
prompts/
    [one SYSTEM/USER .txt file per approved LLM operation]
settings.json
tests/
docs/
```

- [ ] Finalize module ownership and dependency direction. Keep planning and direction free of rendering imports where practical.
- [ ] Keep domain parsing/validation adjacent to stage contracts; transport must know nothing about story semantics.
- [ ] Keep state mutations in explicit Python reducer/commit operations; prompt builders consume read-only snapshots.
- [ ] Ensure CLI and future UI call the same orchestration entry points.
- [ ] Remove globals shared across operations where explicit inputs suffice.
- [ ] Establish a small persistence/checkpoint layer; avoid simultaneous legacy and replacement state writers.
- [ ] Keep the existing settings work, but remove obsolete purpose profiles and formatter flags as their consumers disappear.
- [ ] Retire old modules and paths at cutover; preserve history through Git, not dead code.

## 7. Measure actual cost and actual correctness

The old happy-path counts are only a floor. The prospective plan with five project-level operations (including one narrative review) and four normal per-segment direction calls, with no new-entity discovery, is **5 + 4N**. These are illustrative targets, not acceptance requirements or a claimed benchmark result.

| Segments | Baseline happy path | Illustrative target |
| ---: | ---: | ---: |
| 5 | 35 | 25 |
| 10 | 65 | 45 |
| 20 | 125 | 85 |
| 30 | 185 | 125 |

If a review or discovery is unnecessary, eliminate it; if real evidence establishes a useful separate operation, retain it. The objective is an appropriate workload and reliable output, not achieving a specific request count at the cost of quality.

### Measure the Hydra, not just the happy path

For each representative local-model run, track planned logical operations, **all actual inference requests** (including failed/truncated replies, repairs, retries and reruns), repeated predecessor work, first-pass schema acceptance, first-pass semantic acceptance, tokens/time where available, completed stages, and final artifact quality. Include provider fallbacks if eventually supported. Separate transport failures from model-output defects and code bugs.

| Run / stage | Planned ops | Actual requests | First-pass accepted | Failed attempts | Repeated upstream ops | Wall time | Result / evidence |
| --- | ---: | ---: | --- | ---: | ---: | --- | --- |
| Baseline tavern | TBD | TBD | TBD | TBD | TBD | TBD | Pending measurement |
| Replacement tavern | TBD | TBD | TBD | TBD | TBD | TBD | Pending |
| Other genre / multi-location | TBD | TBD | TBD | TBD | TBD | TBD | Pending |

- [ ] Capture a failed baseline trace with raw responses, exact prompts, retry hierarchy, elapsed times and request totals.
- [ ] Capture one comparable complete baseline run where feasible.
- [ ] Define representative generic fixtures: sparse tavern, different genre, dense explicit source constraints, longer sequences, returning characters/rooms, prop transfers, off-camera persistence and intentional wardrobe changes.
- [ ] Determine the production model(s), hardware, profiles and acceptance thresholds with the user; do not assume a cloud-model pass proves a local-model operation is reliable.
- [ ] Run repeated first-attempt evaluations at the intended runtime and settings; record input, output and observed failure modes, not just successful examples.
- [ ] Verify semantics as well as JSON validity. Use independent review of source fidelity and filmability; do not tune to benchmark-specific answers.
- [ ] Test malformed outputs, missing dependencies, infrastructure errors and interrupted runs intentionally.
- [ ] Compare actual requests, first-pass quality, time and redundant work against baseline.
- [ ] Do not claim the new pipeline improves video quality until rendered acceptance is available.

## 8. Implementation and acceptance sequence

Work vertically, one operation at a time. Avoid building all modules and a giant pipeline first and then spending months debugging its combined behavior.

### Operation completion gate (repeat for P1–P5 and D0–D5)

- [ ] State the operation's purpose, necessity, input, output and named consumer; decide whether it should exist.
- [ ] Obtain approval of schema and actual prompt changes, separately from code approval; use the universal single-file SYSTEM/USER convention and positive-first instruction review.
- [ ] Implement the smallest isolated operation and its deterministic contract checks.
- [ ] Exercise it using captured, realistic upstream inputs without calling upstream LLMs or rendering.
- [ ] Inspect the exact assembled system/user messages, settings and raw outputs through the shared diagnostic tooling; compare JSON and semantic quality without rerunning other operations.
- [ ] Fix the earliest source of recurring defects, then rerun the same operation with representative and varied fixtures. Do not attach a retry loop.
- [ ] Verify first-pass reliability on the intended runtime and record actual evidence and remaining limitations.
- [ ] Integrate it into the pipeline with an explicit accepted artifact and independent rerun checkpoint.
- [ ] Remove redundant old behavior once equivalent or improved behavior is demonstrated.
- [ ] Review and approve before moving on.

### Implementation milestones

- [ ] M0 — Establish the baseline call/failure inventory, select working branch, and approve shared client/templates/contracts/history/diagnostic structure. Build and test exact-request assembly and independent operation execution before calibrating the first production call.
- [ ] M1 — Finish story expansion or approve its bypass behavior.
- [ ] M2 — Finish beat planning and decide narrative review.
- [ ] M3 — Finish character/environment initialization and validate initial WorldState.
- [ ] M4 — Finish conditional entity resolution and creative RAW.
- [ ] M5 — Finish technical annotations, semantic audit/state actions, and audio; decide from real comparative tests whether separate technical/audio calls are needed.
- [ ] M6 — Finish deterministic H3 assembly, reference planning and RenderJob persistence.
- [ ] M7 — Run complete prompt-only generations from fresh story and from accepted existing artifacts; verify explicit failure/resume behavior and no ComfyUI calls.
- [ ] M8 — Remove retired planning paths, duplicate state, formatter framework and retry Hydra from active execution; check that no legacy compatibility path secretly remains active.
- [ ] M9 — Review end-to-end prompt quality and actual inference costs; approve the pre-generation cutover before beginning the post-generation rewrite.

---

# Phase II — Generation and post-generation

**Initial render-only calibration approved on 2026-12-10.** Phase I's six-beat prompt-only run reached all six D1/D3 pairs without extra calls; production cutover and broader acceptance remain pending. Existing render behavior is not declared correct or complete simply because it currently works. Perform a separate architectural review; do not automatically port render-side subsystems either.

The intended seam is RenderJob in, RenderResult out. Reference assets, workflow construction/submission, H3 conditioning, continuity observations, repair/rerender and stitching belong here. Preserve the current explicit state-commit boundary: prompt-only simulation commits its accepted proposed state to its planning checkpoint; a rendered run commits the appropriate transition only with its successful segment record. Keep planned state, visual evidence and accepted runtime state conceptually distinct; visual observations must not silently overwrite authored or canonical facts. Revisit the handling of genuine rendering deviations in Phase II with evidence.

### Initial render-only consolidation

G1 prepares immutable character and environment references from accepted P4/P5 canon. The independent `rendering.references` module emits an asset manifest and reuses the established H3 reference workflows. G2 assembles render jobs and binds actual Picture/Video slots; G3 submits and retrieves media; G4 commits completed segments; G5 stitches. No additional LLM calls, automatic cinematic repair, wardrobe regeneration or speculative prefetch in the initial calibration. Accepted D1 timestamps remain unchanged: the specialized ComfyUI node owns Guide timing. Existing media overlap removal remains a separate render concern.

### Initial Phase II checklist (provisional, not an implementation specification)

- [ ] Map all initial, append, refresh and repair workflows and determine what is still needed.
- [ ] Inventory reference generation, cache/versioning, subject/picture bindings and actual asset dependencies.
- [ ] Preserve and test the working native H3 Guide overlap and location/character reference mechanics.
- [ ] Establish workflow, queue, render, media retrieval and failure contracts independent of LLM orchestration.
- [ ] Define what post-generation vision calls genuinely contribute; delete redundant legacy observations/summaries and avoid another validator stack.
- [ ] Decide which generation defects warrant rerender versus prompt correction; keep recovery bounded, explicit and attributed to the actual failure.
- [ ] Establish the transactional completed-segment checkpoint and resume behavior with the same opening-state identity used for its RenderJob.
- [ ] Reevaluate speculative prefetch/threading only after the synchronous pipeline is reliable and measurement shows benefit; never plan from uncommitted state.
- [ ] Verify stitching, audio continuity, trimming, final render completion and cleanup.
- [ ] Run full prompt-to-render acceptance on the intended local hardware across varied stories and compare with the baseline.
- [ ] Approve Phase II cutover and removal of the remaining legacy code.

---

## Decision and progress log

Update this section as decisions are made. A checked architecture principle is not an implemented or tested feature. Keep proposed items unchecked until accepted; record actual commit/test/run evidence for completed milestones.

| Date | Decision / progress | Status / evidence |
| --- | --- | --- |
| 2026-12-07 | Split rewrite before and after generation; no automatic porting of existing features | Agreed |
| 2026-12-07 | Treat LLM calls as reliable coding operations; fix root cause instead of adding retry loops | Agreed |
| 2026-12-07 | Follow Pixel Alchemy Automator's LLM-call organization and remove legacy formatters entirely | Agreed |
| 2026-12-07 | One canonical text file per LLM operation with SYSTEM/USER sections, named placeholders and explicit JSON contract; positive-first prompt writing; independent operation testing | Agreed architecture, implementation pending |
| 2026-12-07 | Pixel Alchemy source reviewed; adopt shared contracts, prompt assembly, operation isolation, diagnostic history and deterministic decisions; leave legacy aliases, adapters and nested retry/fallback machinery behind | Reviewed; implementation pending |
| 2026-12-07 | Evaluate evidence-based severity findings and a full-scene generation call including timing/camera/audio | Proposed experiments, not yet approved as production stage changes |
| 2026-12-07 | Static baseline review at c240555; happy-path calls mapped | Reviewed; actual retry-amplified run costs still unmeasured |
| 2026-12-07 | Proposed Stage P1–P5 and D0–D5, module layout and RenderJob boundary | Pending individual review and approval |

| 2026-12-09 | Sequential D1/D3 calibration implemented; physical StateAction simulation replaced with advisory continuity in this path | Code reviewed at bf162dd5; full local acceptance pending |
| 2026-12-09 | P5 local run stopped on incomplete JSON despite host finish_reason=stop | Runtime blocker; cause unverified; see HANDOFF.md |

### Open decisions (resolve within the relevant stage, not all upfront)

- [ ] What is the target production model/profile and required first-pass acceptance rate?
- [ ] What exact planning source assignments and beat fields are necessary?
- [ ] Does a distinct narrative review earn its place after improving beat generation?
- [ ] What is the minimal character/environment/WorldState contract?
- [ ] What structured RAW representation yields good local-model choreography without overconstraining creativity?
- [ ] Which semantic audit/event-extraction responsibilities actually require a model?
- [ ] Can one complete-scene operation handle choreography, timing, camera and audio as reliably as separate calls for multi-segment Director runs?
- [ ] Which severity findings are useful for Director's narrative, scene and post-render review, and how should Python distinguish advisory issues from hard blockers?
- [ ] What explicit local transport retry budget, if any, is justified?
- [ ] How should completed legacy projects/checkpoints be handled at cutover (support, migrate, or require a new run)?

**Next action (2026-12-10):** G1 and G2 initial local execution passed. G3/G4 implemented; render the first segment with `python -m rendering.sequence --limit 1`, then resume the full sequence and inspect media before implementing G5 stitching. P3, D3 object-continuity reconciliation and production cutover remain deferred.
