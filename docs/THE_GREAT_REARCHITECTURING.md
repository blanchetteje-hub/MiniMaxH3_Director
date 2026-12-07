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
- [x] Use Pixel Alchemy Stew as the reference for LLM architecture, rather than extending the legacy Director framework.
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

#### P1 — Story expansion (keep; independently runnable)

- Input: authored story/summary, authored subject/canon constraints, total duration, and segment-count intent.
- Output: film-ready continuous prose that preserves explicit source events and outcomes; invent plausible connective detail only where the author leaves room.
- Consumer: beat planning and later world initialization.
- No character extraction, beat segmentation, physical-state simulation, or camera formatting in this pass.

Checklist:
- [ ] Define what makes a story expansion correct, including explicit ending, event ordering, and permissible inventions.
- [ ] Decide how to distinguish summary input from supplied expanded story; support an explicit bypass without silently regenerating the user's prose.
- [ ] Agree on the exact input/output contract and user-owned prompt.
- [ ] Calibrate in isolation against short/sparse and detailed stories, including the original tavern fixture.
- [ ] Save and reuse an accepted expanded story; no later-stage failure may silently replace it.
- [ ] Approve P1 before proceeding.

#### P2 — Beat planning (keep; simplify)

- Input: authoritative source, working story, durations/count, authored beat constraints.
- Output: ordered beat records, with stable IDs, source responsibilities and a clear endpoint/boundary for each clip.
- Consumer: narrative review and Director.
- Python owns count, indexing, allocation arithmetic and source-span integrity where possible. The LLM owns interpreting the story and arranging meaningful visible events.
- A beat is a narrative assignment, not a fully directed scene or a simulated world-state transaction.

Checklist:
- [ ] Specify minimum beat record fields and how to represent exact source assignments.
- [ ] Ensure the final beat owns the original story's ending; preserve individual participants, event order and distinct outcomes.
- [ ] Require exactly the requested beats, with deterministic ordering and structural checks.
- [ ] Decide how to ingest manually supplied beats and source assignments.
- [ ] Approve contract/prompt and demonstrate first-pass beat-plan quality independently.
- [ ] Remove the duplicated macro-arc requirement if source assignment and progress can be represented in the plan itself.
- [ ] Approve P2.

#### P3 — Narrative review (redesign; earn its place)

The current beat audit performs narrative and physical reasoning and builds a second predicted state system. Proposed replacement: review the complete narrative plan, or a bounded meaningful portion for long stories. Evaluate actual source fidelity, omitted or duplicated events, misleading transitions, and beat-boundary feasibility. Do not validate every possible physical interpretation of a one-sentence assignment.

Checklist:
- [ ] Establish which genuine narrative failures P2 still produces after calibration.
- [ ] Determine whether a review operation is needed at all; use evidence rather than inertia.
- [ ] If needed, design one concise review result with specific affected beat IDs and evidence of defects.
- [ ] Reject cosmetic or speculative findings as blockers; Python handles structural invariants.
- [ ] Define how the user can inspect/correct a defective plan without regenerating accepted upstream artifacts.
- [ ] Remove per-beat semantic validation and planning-only persistent-state extraction if replacement meets the acceptance bar.
- [ ] Approve P3 or record a deliberate decision to omit it.

#### P4 — Character initialization (merge canon and details)

Today, character_canon runs before expansion despite its output not being passed to the story-expansion or story-to-beats requests; character_details later handles clothing again and establishes opening presence. Proposed: one coherent initialization operation after the accepted story/beat plan, with authored details available to all earlier stages that need them.

Checklist:
- [ ] Determine the minimal canonical character schema: identity, visual description, applicable clothing, explicit additional facts, initial presence/location/state.
- [ ] Keep user-defined identities and pictures immutable; distinguish explicit and generated facts.
- [ ] Distinguish present before Beat 1, entering during Beat 1, absent and unknown.
- [ ] Establish consistent initial appearance and attire without inventing conflicts.
- [ ] Decide how unnamed functional participants and genuinely new subjects receive stable identities.
- [ ] Ensure Python assigns IDs and owns registration; the LLM supplies semantic facts.
- [ ] Test against returning characters, crowds, unnamed roles, and sources with no defined subjects.
- [ ] Approve P4; retire duplicate canon/details stages.

#### P5 — Environment initialization (keep concept; replace internals)

Today, one consolidated request wraps four historical tasks: locations, static setting, spatial refinement, structured setting. Proposed: a single environment contract describing only the stable facts the Director and H3 actually require.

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

#### D1 — Creative RAW (retain separate)

This is the creative heart of the application. Convert the current beat, localized source context and committed opening state into concrete visible actions and dialogue. Do not bury creative direction under formatting, arbitrary parsing, redundant validation, or historical context.

- [ ] Define the smallest sufficient context, including the current assignment, required characters/props, opening state, and next boundary where useful.
- [ ] Decide whether to represent RAW internally as structured action records rather than parse arbitrary scene prose (illustrative design, not yet approved).
- [ ] Preserve creative latitude, story facts, explicit dialogue where required, causal order, visible movement and physical plausibility.
- [ ] Define speaker/identity handling; prefer unambiguous names or approved references over downstream pronoun-repair machinery.
- [ ] Test actual local-model RAW quality in isolation before layering on timing or review.
- [ ] Approve D1.

#### D2 — Technical direction (retain provisionally; simplify)

Timing and camera direction are separable from creative choreography. Preserve the creative actions verbatim while adding technical annotations. The final H3 syntax is the responsibility of deterministic assembly, not a model-specific prose formatter.

- [ ] Decide which timing decisions genuinely require semantic judgment and which Python can calculate.
- [ ] Specify timing and camera annotations keyed to immutable action IDs, if action records are adopted.
- [ ] Validate monotonic timestamps, duration limits, references and action preservation in Python.
- [ ] Preserve H3 continuation/overlap offset requirements and meaningful camera continuity.
- [ ] Eliminate elaborate pronoun-edit protocols if D1 reliably produces unambiguous identity references.
- [ ] Demonstrate that technical direction does not rewrite dialogue or actions.
- [ ] Approve D2.

#### D3 — Scene validation and state actions (redesign)

This is the proposed main pre-render semantic boundary. Verify the actual directed scene against its assigned source and opening WorldState; extract only durable, relevant changes. Python validates exact IDs, state invariants, and dry-runs state actions transactionally. A scene audit is not permission to change the narrative.

- [ ] Enumerate the physical and semantic checks that are backed by real failures.
- [ ] Remove checks that duplicate the beat-plan review or deterministic validation.
- [ ] Decide the smallest scene-review and state-action contract; split responsibilities only where isolation is demonstrably beneficial.
- [ ] Verify identity, presence, location/support, wardrobe and relevant prop ownership/transfer where applicable; do not simulate incidental actions unnecessarily.
- [ ] Return actionable evidence, not a vague invalid verdict.
- [ ] Keep accepted RAW immutable; no validator rewriting the scene in place.
- [ ] Prove a rejected candidate cannot mutate committed state.
- [ ] Prove valid state actions dry-run against the exact opening snapshot and preserve off-camera persistence.
- [ ] Approve D3.

#### D4 — Audio direction (keep concept)

Create soundscape and non-diegetic music as distinct semantic tasks. They may share one request if reliable. Preserve established audio continuity where applicable; audio must not regenerate already valid creative RAW or invalidate unrelated scene content.

- [ ] Establish what audio information H3 needs and what the no-music option bypasses.
- [ ] Decide whether the existing combined audio operation is sufficient or needs simplification.
- [ ] Agree on how missing or invalid audio is reported and handled without hidden recovery or rewriting the scene.
- [ ] Test dialogue preservation, continuing ambience, music disabled and intentional silence.
- [ ] Approve D4.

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
- [ ] Store one explicit, readable, user-owned prompt per operation, following the Pixel Alchemy approach.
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

Use the existing Pixel Alchemy implementation as a concrete example, not as a second framework to copy wholesale. The `pixel_alchemy_automator` repository already separates prompt files, named stages, output contracts, provider/transport routing, and logs. Its `tools/assemble_manual_prompt.py` can capture the exact request without running the model. Relevant reference points include `prompts/`, `pixel_alchemy/llm_contract.py`, `pixel_alchemy/codex_schemas.py`, `pixel_alchemy/provider_router.py`, and `tools/assemble_manual_prompt.py`. Reuse the architectural lessons, not its entire fallback/retry machinery.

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
- [ ] Load editable prompts from clear named files, with no hidden prompt mutation.
- [ ] Implement a single-stage runner with fixture input, exact assembled prompt export, raw response, validation result and accepted artifact.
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
        contracts.py
    generation/
        comfyui.py
        workflows.py
        continuity.py
        stitching.py
    pipeline.py
    checkpoint.py
    main.py
prompts/
    [one file per approved LLM operation]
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
- [ ] Obtain approval of schema and actual prompt changes, separately from code approval.
- [ ] Implement the smallest isolated operation and its deterministic contract checks.
- [ ] Exercise it using captured, realistic upstream inputs without calling upstream LLMs or rendering.
- [ ] Inspect the exact system/user messages, settings and raw outputs; compare JSON and semantic quality.
- [ ] Fix the earliest source of recurring defects, then rerun the same operation with representative and varied fixtures. Do not attach a retry loop.
- [ ] Verify first-pass reliability on the intended runtime and record actual evidence and remaining limitations.
- [ ] Integrate it into the pipeline with an explicit accepted artifact and independent rerun checkpoint.
- [ ] Remove redundant old behavior once equivalent or improved behavior is demonstrated.
- [ ] Review and approve before moving on.

### Implementation milestones

- [ ] M0 — Establish the baseline call/failure inventory, select working branch, and approve shared client/contracts/diagnostic structure.
- [ ] M1 — Finish story expansion or approve its bypass behavior.
- [ ] M2 — Finish beat planning and decide narrative review.
- [ ] M3 — Finish character/environment initialization and validate initial WorldState.
- [ ] M4 — Finish conditional entity resolution and creative RAW.
- [ ] M5 — Finish technical annotations, semantic audit/state actions, and audio.
- [ ] M6 — Finish deterministic H3 assembly, reference planning and RenderJob persistence.
- [ ] M7 — Run complete prompt-only generations from fresh story and from accepted existing artifacts; verify explicit failure/resume behavior and no ComfyUI calls.
- [ ] M8 — Remove retired planning paths, duplicate state, formatter framework and retry Hydra from active execution; check that no legacy compatibility path secretly remains active.
- [ ] M9 — Review end-to-end prompt quality and actual inference costs; approve the pre-generation cutover before beginning the post-generation rewrite.

---

# Phase II — Generation and post-generation

**Deferred until Phase I's interface and prompt-only acceptance are agreed.** Existing render behavior is not declared correct or complete simply because it currently works. Perform a separate architectural review; do not automatically port render-side subsystems either.

The intended seam is RenderJob in, RenderResult out. Reference assets, workflow construction/submission, H3 conditioning, continuity observations, repair/rerender and stitching belong here. Preserve the current explicit state-commit boundary: prompt-only simulation commits its accepted proposed state to its planning checkpoint; a rendered run commits the appropriate transition only with its successful segment record. Keep planned state, visual evidence and accepted runtime state conceptually distinct; visual observations must not silently overwrite authored or canonical facts. Revisit the handling of genuine rendering deviations in Phase II with evidence.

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
| 2026-12-07 | Follow Pixel Alchemy Stew's LLM-call organization and remove legacy formatters entirely | Agreed |
| 2026-12-07 | Static baseline review at c240555; happy-path calls mapped | Reviewed; actual retry-amplified run costs still unmeasured |
| 2026-12-07 | Proposed Stage P1–P5 and D0–D5, module layout and RenderJob boundary | Pending individual review and approval |

### Open decisions (resolve within the relevant stage, not all upfront)

- [ ] What is the target production model/profile and required first-pass acceptance rate?
- [ ] What exact planning source assignments and beat fields are necessary?
- [ ] Does a distinct narrative review earn its place after improving beat generation?
- [ ] What is the minimal character/environment/WorldState contract?
- [ ] What structured RAW representation yields good local-model choreography without overconstraining creativity?
- [ ] Which semantic audit/event-extraction responsibilities actually require a model?
- [ ] What explicit local transport retry budget, if any, is justified?
- [ ] How should completed legacy projects/checkpoints be handled at cutover (support, migrate, or require a new run)?

**Next action:** review the actual baseline failure/retry trace, agree on the initial implementation approach and common operation contract, then take the story expansion operation in isolation. Do not start the post-generation redesign or add more LLM heads to the legacy pipeline while doing so.
