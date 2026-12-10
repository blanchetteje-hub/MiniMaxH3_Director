# LLM Prompt / Call Inventory

**Branch audited:** `director-split-refine` (2026-10-13). **Primary source:** `minimax.py` and `story_planner.py`, including the text request profile map and observed call sites. This is an **index of LLM calls, not verbatim user/system prompt text**: runtime prompts remain user-owned in source. Do not edit prompts merely to make the descriptions here match.

**How to read:** `purpose` selects one of four immutable sampling/reasoning profiles. Context budgets and output-token limits are maintained separately per purpose. Unknown text purposes use `EXTRACTOR_LLM_SETTINGS` plus the standard context/output defaults. `visual_end_state` uses a separate multimodal vision request. A listed purpose does not guarantee execution on every run; some calls are conditional, diagnostic, compatibility, or legacy paths.

## Current rewrite calibration operations (2026-12-09)

Verified against main at bf162dd5. The older catalog below includes legacy operations; inclusion does not imply that an operation executes in the replacement calibration path.

| Purpose | Settings profile | Input | Output |
|---|---|---|---|
| `environment_architect` (P5) | `SMART_CREATIVE_LLM_SETTINGS` | Authored and expanded story, Subjects, canon, beats, visual style | Opening environment JSON v5: location, approximate dimensions, appearance, circulation and important items (name, description, kind; optional capabilities) |
| `director_h3` (D1) | `SMART_EXTRACTOR_LLM_SETTINGS` | Assigned beat, duration, cast, opening continuity, environment, references, visual style, corrective feedback where applicable | Creative H3 sections: retention analysis, detailed description, soundscape and music; Python assembles subject definitions |
| `director_h3_validation` (D3) | `SMART_EXTRACTOR_LLM_SETTINGS` | Current/next beat, cast and references, opening continuity, environment, immutable candidate H3 prompt | `valid`, `issues`, `continuity`; Python merges independently valid advisory continuity facts and records warnings |

D1 and D3 are exercised together by the prompt-only `director_sequence.py` runner. D3 does not return physical StateActions in this path. See HANDOFF.md for retry and checkpoint behavior, and THE_GREAT_REARCHITECTURING.md for the current architecture. This supplement is not a complete re-audit of the legacy catalog.

## Call catalog

| `purpose` identifier | Settings constant | Purpose | Passed in (summary) | Returns (summary) |
| --- | --- | --- | --- | --- |
| `story_expansion` | `SMART_CREATIVE_LLM_SETTINGS` | P1: expand the authored source into film-ready narrative | Story, authored Subjects/canon, duration/count and beat constraints | `{"story":"..."}` |
| `story_to_beats` | `SMART_EXTRACTOR_LLM_SETTINGS` | P2: create the whole ordered plan in one call | Authored story, expanded story, Subjects/canon, duration/count and constraints/exclusions | `{"beats":[{"beat_number":1,"beat_text":"..."}]}` |
| `story_to_beats_repair` (legacy) | `SMART_EXTRACTOR_LLM_SETTINGS` | Repair invalid beat derivation | Original story, draft beats, specific validation issue | Corrected beats |
| `character_initialization` | `SMART_CREATIVE_LLM_SETTINGS` | Initialize the entire cast once after beat planning | Authored source, Subjects, canon, expanded story and beats | Character records with age, gender, clothing, extra facts, opening presence/state/reason |
| `character_canon` (legacy helper) | `SMART_CREATIVE_LLM_SETTINGS` | Establish stable configurable character facts | Story, predefined Subjects and configured canon fields | Canonical character facts |
| `story_subject_wardrobe_extract` | `SMART_CREATIVE_LLM_SETTINGS` | Determine one Subject's canonical appropriate wardrobe | Expanded story, Subject identity, appearance and setting | Structured/canonical wardrobe for that Subject |
| `story_location_extract` | `EXTRACTOR_LLM_SETTINGS` | Identify story locations and initial setting | Expanded story and established story context | Overall and opening location information |
| `static_setting_extract` | `EXTRACTOR_LLM_SETTINGS` | Extract permanent location facts without action-only objects | Expanded story and named location context | Static setting description |
| `story_setting_spatial_refine` | `SMART_CREATIVE_LLM_SETTINGS` | Lay out a physically coherent static environment | Extracted setting and location constraints | Spatially refined setting text |
| `story_setting_extract` | `SMART_EXTRACTOR_LLM_SETTINGS` | Serialize canonical location geometry and text | Refined static layout and source location details | Location-state JSON plus matching literal prose |
| `director_raw_scene_subject_resolution` | `SMART_EXTRACTOR_LLM_SETTINGS` | Identify animate Subjects present from the beginning | Complete finalized beat list, known Subjects and opening context | Functional names and supported initial states |
| `director_raw_scene_repair` | `SMART_EXTRACTOR_LLM_SETTINGS` | Repair only the RAW scene for any Director RAW-scene validator finding | Rejected RAW prompt and concrete validator error bullets | Corrected RAW prompt text |
| `registered_subject_story_start_presence` | `SMART_EXTRACTOR_LLM_SETTINGS` | Classify one authored Subject's opening presence | Full beats/story and one registered Subject with source evidence | Present/absent/unknown classification with evidence |
| `world_state_current_segment_subjects` | `SMART_EXTRACTOR_LLM_SETTINGS` | Register identities needed for the current Beat before RAW | Current Beat/source, registered Subject context | New current-segment identity records; no inferred entry/presence |
| `world_state_current_segment_props` | `SMART_EXTRACTOR_LLM_SETTINGS` | Identify explicitly needed persistent props for this Beat | Current Beat/source and registered Subject, prop, location/support vocabulary | Narrow prop registration candidates and initial placement |
| `director_world_state_events` | `SMART_EXTRACTOR_LLM_SETTINGS` | Extract explicitly described persistent physical events in RAW order; do not judge WorldState legality or infer unshown actions | Validated RAW scene | `{"events":[{"action":"...","actor":"...","object":null,"source":null,"destination":null,"relation":null,"result":null}]}` |
| `director_world_state_events_repair` | `SMART_EXTRACTOR_LLM_SETTINGS` | Repair only a malformed event list against the same immutable RAW | Immutable RAW, rejected event response and exact schema/shape issue | Complete corrected `{"events":[...]}` response using the same event schema |
| `source_unit_state_effects` | `SMART_EXTRACTOR_LLM_SETTINGS` | Extract explicit durable source effects | One exact source unit and state context | Typed persistent effects, not activity alone |
| `source_unit_terminal` | `SMART_EXTRACTOR_LLM_SETTINGS` | Classify whether a source unit is terminal | Story and current source unit | Binary terminal decision |
| `source_unit_hard_reset` | `SMART_EXTRACTOR_LLM_SETTINGS` | Classify whether a new source unit resets story state | Adjacent source units | Binary hard-reset decision |
| `source_unit_split_gate` | `SMART_EXTRACTOR_LLM_SETTINGS` | Decide whether a source unit can be split at an enumerated boundary | Source unit and legal cut candidates | Binary split decision |
| `source_unit_cut_choice` | `SMART_EXTRACTOR_LLM_SETTINGS` | Select a Python-enumerated legal source cut | Source unit and exact candidates | Selected cut candidate |
| `source_unit_visible_responsibility` | `SMART_EXTRACTOR_LLM_SETTINGS` | Decide whether a source unit requires a concrete visible event | One source unit | Binary visible-event decision |
| `source_unit_local_relation` | `SMART_EXTRACTOR_LLM_SETTINGS` | Relate adjacent source units for grouping | Two adjacent source units | MERGE or NEW_TASK |
| `macro_arc_create` | `SMART_CREATIVE_LLM_SETTINGS` | Create a chapter/arc plan | Authoritative story and allocation constraints | Arc/chapter plan |
| `macro_arc_validate` | `SMART_EXTRACTOR_LLM_SETTINGS` | Check arc/source responsibility | Source text and candidate arc | Validity and specific issue |
| `macro_arc_majority_validate` | `SMART_EXTRACTOR_LLM_SETTINGS` | Check explicit majority/repetition allocation | Source emphasis and candidate chapter/beat plan | Majority/repetition validity assessment |
| `macro_arc_majority_tail_repair` | `SMART_CREATIVE_LLM_SETTINGS` | Repair majority-process placement | Affected arc portion and validator feedback | Corrected arc tail |
| `macro_arc_repair` | `SMART_CREATIVE_LLM_SETTINGS` | Repair an arc defect | Story, candidate arc and validation failure | Revised arc plan |
| `beat_generation` | `SMART_CREATIVE_LLM_SETTINGS` | Write assigned visible Beats | Authoritative source, assigned events, budget, Subject canon and relevant prior context | Specified number of Beats |
| `beat_story_validation` | `SMART_EXTRACTOR_LLM_SETTINGS` | Check assigned work, participants, later-event boundaries, and story fidelity | Previous Beat, current state, current/reserved jobs, state effects, candidate Beat | Story-specific validity and issue |
| `beat_state_validation` | `SMART_EXTRACTOR_LLM_SETTINGS` | Check physical continuity and persistent state effects/final state | Same context as Story Validator | State-specific validity and issue |
| `beat_destination_presence_extract` | `EXTRACTOR_LLM_SETTINGS` | Extract source-unit destination presence | Source unit and relevant established context | Structured destination/presence facts |
| `beat_instruction_review` | `SMART_EXTRACTOR_LLM_SETTINGS` | Review beat instructions for clarity and usable staging | Beat instructions and applicable source context | Specific issue or approval result |
| `beat_finite_endpoint_extract` | `EXTRACTOR_LLM_SETTINGS` | Observe whether finite assigned activity has completed | Exact finite assignment and candidate Beat | Complete/ongoing/not-applicable classification |
| `beat_coherence_validation` | `SMART_EXTRACTOR_LLM_SETTINGS` | Check physical and causal plausibility inside a Beat | Accepted-candidate Beat, source and relevant known state | Coherence validity and issue |
| `beat_repair` | `SMART_CREATIVE_LLM_SETTINGS` | Repair a specific assigned Beat | Original assignment, failed Beat and validator issue | Corrected Beat |
| `accepted_beat_state_extract` | `EXTRACTOR_LLM_SETTINGS` | Capture auxiliary post-Beat persistent facts | Accepted Beat and prior state/source context | Structured state patch |
| `director_raw_scene_creative` | `SMART_CREATIVE_LLM_SETTINGS` | Write an untimed creative scene for the current Beat | Current/next Beat, readable opening WorldState, previous-shot context, static setting and Subject definitions | Untimed action sentences |
| `add_scene_timing_refiner` | `SMART_EXTRACTOR_LLM_SETTINGS` | Assign one start timestamp to each numbered action in an 8-second video while preserving action order | Numbered nonempty RAW action lines | `{"status":"ok|not_enough_time","timestamps":["00:00.000",...]}`; return an empty timestamp array when time is insufficient; Python normalizes unambiguous local-time spellings, validates them, and assembles the original action text |
| `add_camera_refiner` | `SMART_CREATIVE_LLM_SETTINGS` | Add separately tagged camera instructions without changing timed actions | Accepted timed RAW and current Beat | Camera-refined scene or unchanged timed scene |
| `director_raw_scene_physical` | `SMART_EXTRACTOR_LLM_SETTINGS` | Check untimed RAW movement, spatial order, and actual unsupported support/elevation changes; ordinary movement across an already-occupied surface is not a support change | Current Beat, untimed RAW, previous shot end, known Subjects and fixed setting | Physical validity and concrete issue |
| `director_raw_scene_prop_state` | `SMART_EXTRACTOR_LLM_SETTINGS` | Check untimed RAW prop identity, transfers, and persistent object results | Current Beat, untimed RAW, previous shot end, prop ledger and static setting | Prop/state validity and issue |
| `validate_timing_valid` | `SMART_EXTRACTOR_LLM_SETTINGS` | After timestamp assignment, check whether sequential actions fit their intervals before camera refinement | Timed RAW scene and segment duration contract | Timing validity and issue |
| `director_raw_scene_pronoun_resolution` | `EXTRACTOR_LLM_SETTINGS` | Disambiguate person pronouns without rewriting RAW | Accepted RAW and established Subject names | RAW with unambiguous pronouns replaced or unchanged RAW |
| `director_raw_scene_visible_subject_resolution` | `SMART_EXTRACTOR_LLM_SETTINGS` | Match visible foreground Subjects to registered identities or mark genuinely new identities | Accepted RAW and the registered Subject name/`<Subject N>` vocabulary | `{"subjects":[{"raw_name":"...","subject_id":null,"is_new":true}]}` for new identities, or the exact registered `<Subject N>` with `is_new:false`; Python resolves references and applies canonical-name substitutions without changing actions or timestamps |
| `director_h3_soundscape` | `CREATIVE_LLM_SETTINGS` | Extract audible ambience and effects | Accepted RAW scene and prior relevant audio context | One overall_soundscape value |
| `director_h3_music` | `CREATIVE_LLM_SETTINGS` | Choose or continue the underscore | Current scene, context and previous segment music | One non_diegetic_music cue |
| `continuity_attachment_extract` | `EXTRACTOR_LLM_SETTINGS` | Identify meaningful physical object attachments | Continuity/scene text, Subjects and known objects | Attachment relationships or filtered object facts |
| `continuity_combined_reduced_state` | `SMART_EXTRACTOR_LLM_SETTINGS` | Extract a compact changed-state delta | Committed continuity, newest segment, registered Subjects and relevant Beat context | Structured continuity delta |
| `continuity_state_validation` | `SMART_EXTRACTOR_LLM_SETTINGS` | Check proposed continuity against newest RAW | Newly extracted continuity, established state and newest segment | Validation feedback for delta retry |
| `continuity_phase_2_h3_opening` | `EXTRACTOR_LLM_SETTINGS` | Select compact immediate H3 opening facts | Canonical/observed state, active Subjects and scene context | Concise opening continuity facts |
| `combined_continuity` | `SMART_EXTRACTOR_LLM_SETTINGS` | Update combined legacy continuity | Newest accepted prompt, prior continuity and Subject/prop context | Updated structured continuity observation |
| `subject_continuity` | `SMART_EXTRACTOR_LLM_SETTINGS` | Summarize persistence of Subjects | Recent segment outputs and known Subject definitions | Subject-state continuity summary |
| `final_h3_action_preservation` | `SMART_EXTRACTOR_LLM_SETTINGS` | Compare RAW action with final H3 action | Paired same-timestamp RAW/H3 micro-actions | PRESERVED / OMITTED / CHANGED verdict |
| `json_repair` | `EXTRACTOR_LLM_SETTINGS` | Repair malformed JSON without changing intended semantics | Invalid LLM JSON, target schema/parse issue | Parseable corrected JSON |
| `director_h3_formatter` | `EXTRACTOR_LLM_SETTINGS` | Legacy/optional H3 format translation | Accepted RAW, Subject definitions and H3 formatting contract | Formatted H3 fields, where still invoked |
| `director_raw_scene_coherence` | `SMART_EXTRACTOR_LLM_SETTINGS` | Legacy semantic RAW coherence evaluation | Beat/RAW and established opening context | Coherence verdict and issue, if invoked |
| `visual_end_state` | `VISION_LLM_SETTINGS` | Observe visible final-frame continuity (separate vision path) | Rendered segment image(s) and observed-state extraction instructions | Visual end-state observations |

## Routing and coverage notes

- Text calls use one non-overlapping `LLM_PURPOSE_PROFILES` mapping. Purpose-specific context and max-output requirements are independent maps; the four profiles contain neither value.
- `visual_end_state` uses the separate image-capable request implementation and `VISION_LLM_SETTINGS`; it does not fit one of the four text profiles and remains the only call outside the standardized profile router.
- Director RAW generation and WorldState event extraction are separate. The event extractor runs only after RAW validators/repairs and Subject resolution accept the RAW, and receives only the immutable accepted RAW. Python resolves event names against opening WorldState, translates representable events into existing StateActions, omits reducer-confirmed no-ops, and dry-runs them through the existing reducer. Malformed event JSON alone receives bounded event-list repair; entity-resolution or reducer failures fail closed and never rewrite accepted RAW. Reducer-valid actions are attached to the completed Segment result for the existing commit boundary. The RAW request retains readable WorldState continuity, including Subject locations/supports and held props, without receiving an action vocabulary.
- Some compatibility helpers (for example recent-results summary, continuity delta/validation or generic JSON repair) can be called through injected `llm_request` and inherited metadata. The table names the stable explicit purposes; helper calls without an explicit identifier are not separate canonical `purpose` names.
- Context and max-output budgets remain per-request requirements, including 60,000-token story-pipeline contexts and specialized completion sizes. The default text-request output cap is 2048 tokens; purpose caps that were 1024 are now 2048. Smaller and larger task-specific caps remain unchanged. The separate image-capable `visual_end_state` request cannot use a text profile.
- The settings profile, live input shape, output schema, and prompt strings can change independently. When a call is added/removed or its route/contracts change, update this file from actual call sites and update the handoff with the active implementation details. Do not use this index as an alternative runtime source of truth.
