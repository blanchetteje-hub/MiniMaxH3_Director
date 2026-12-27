# Current architecture

`minimax.py` is the CLI and shared engine adapter; `pipeline.py` is the only production orchestrator. The six LLM stage types are P1, P2, P4, P5, D1 and D3; D1 and D3 repeat for each beat. Stages own their complete prompts, parsing, and semantic validation. The transport returns raw model content without injecting schemas or repairing responses. Each structured stage uses the shared deterministic syntax decoder before its own semantic validation. D3 acceptance gates rendering. The existing pipeline runtime, render prefix checkpoints, immutable input manifest, authored reference handling and assembly are unchanged.

Reference ownership is explicit whenever authored Subject/Picture definitions exist. Otherwise CLI images are unassigned character identity inputs (numbered and hashed in the input manifest). P4 identifies eligible main characters in first-introduction order and validates/persists the one-to-one Picture assignments alongside canonical cast and opening presence. The pipeline projects accepted ownership to D1/D3 reference definitions and G1 identity sources; G2 still performs its own dense per-segment slot remapping. Pictures never implicitly become Subjects in the text parser. Existing explicit/no-image P4 artifacts retain their original schema and fingerprints.

The CLI's `--direct-and-generate` entry point loads stage-validated P2/P4/P5 artifacts from configured project files or a selected planning run, snapshots them in the input manifest, and enters the same D1/D3 → G1–G5 path with a fresh run root. P4/P5 expose inference-free artifact validators; no planning fallback or second render implementation exists. `--repeat N` wraps this entry point or the regular pipeline, allocating a new manifest and run root per variant, with incremented render seeds and provider-range LLM seeds. Resume remains manifest-driven. Parallel cancellation cancels not-yet-started render futures and drains active work before releasing run resources.


| Component | Responsibility |
| --- | --- |
| narrative_planning | P1/P2 |
| character_initialization | P4 |
| environment_initialization | P5 |
| director_h3, director_h3_validation, director_sequence | D1/D3 and accepted continuity |
| pipeline_runtime, ai_runtime | Provider selection, failover and GPU coordination |
| rendering/references, workflows, renderer, sequence, stitching | G1–G5 |
| run_logging | Isolated per-run logging |
| minimax | CLI, configuration, input parsers, raw LLM and ComfyUI/media helpers |

The cleanup preserves all prior tracked code in `legacy/`. The archived minimax is a full pre-refactor snapshot, not a fallback. Old tests and UI are archival only. Do not import legacy modules or add the legacy directory to runtime paths. Historical design notes are retained for reference, not runtime requirements.

Run `python -m pytest` for the active suite. A real LLM/ComfyUI run is still required to validate live infrastructure.

P5 validates its own compact map directly. D3 owns advisory continuity; the former physical-action WorldState reducer is archived and never constructed by the active stages. Existing canonical JSON field names remain unchanged for resume compatibility.

## Production qualification boundary

The versioned `qualification/` package is an external test client, not a production dependency. Its isolated worker calls the normal CLI and configures fixed authoring inputs and LLM seeds. The audit layer consumes production manifests, accepted prompts, reference assets, checkpoints and delivered media. Runtime evidence is captured from run logs; generic provider and GPU lease diagnostics are emitted by `pipeline_runtime.py`. The two fault modes inject an HTTP 503 at the remote transport boundary and abrupt process loss after a durable G4 commit. No production stage knows about a benchmark story or a fault schedule.

See [Production qualification](PRODUCTION_QUALIFICATION.md) for fixture definitions, campaign reproducibility, the live release gate and operational safety. Visual inspection remains a separate future architectural component.

## LLM output contract

P1 returns one plain-prose string. P2, P4, P5, D1 and D3 return JSON; each structured system prompt must end with the complete expected output structure, including nested entries and permitted values described immediately above it. Examples must be valid JSON, not ellipses or pseudo-JSON. `llm_json.decode` first performs strict JSON decoding, rejecting duplicate keys and non-JSON constants. On a syntax error only, it may insert missing separators or closing delimiters after complete values, or remove trailing commas, without editing strings or primitive values. Ambiguous or incomplete tokens fail closed. Stage validators still own schema and semantic validity; saved artifacts are not repaired. Every successful repair is logged by stage and counted in qualification metrics. No LLM repair fallback is used inside the decoder; bounded content correction belongs to the relevant stage. No new dependency is used.

P5 environment items have exactly name, description and kind; obsolete capabilities are removed from the wire and canonical contracts. Environment checkpoint version 6 invalidates prior P5 artifacts. P1 and other changed prompt inputs invalidate their corresponding planning/canon caches. Use fresh runs across revisions rather than mixing accepted Director or rendering checkpoints.

P2 owns a maximum of three content attempts, including schema/count and authored constraint validation. Each correction receives the original request, latest rejected response and validation feedback. Rejections are retained under the run's `p2_rejections/` directory. Transport failures remain transport-owned; P1 is never regenerated by the correction loop.

D3 independently permits up to three verdict attempts for the exact same D1 candidate. Schema failures retain the rejected raw response and diagnostic in `director/d3_rejections/`; the original validation request is preserved and the latest rejected response and error are supplied for correction. Only an actionable, valid negative verdict requests a new D1 candidate. Malformed responses never advance opening continuity or publish a render. A pending D3 candidate is checkpointed by input and candidate hashes; resume validates the same candidate first, including legacy saved D3-error artifacts. Transport failures and upstream opening state conflicts still stop the run.

## Pending change: native Add Guide overlap ownership

Manual CP cinematic A/B comparisons (2026-12-19, 22-frame guide at 24 FPS): in the first comparison, trimming the predecessor tail (A) produced a subtler seam blink than trimming the successor head (B, current pipeline). In a second comparison, B was better. Neither strategy is established as universally preferable.

TODO: move overlap selection into G5 while preserving complete raw generated clips and explicit guide-window metadata in G3/G4. Investigate adaptive seam selection across all 23 possible overlap boundaries (including A and B), using inexpensive visual and motion consistency and audio continuity metrics calibrated against human judgments. This is a research candidate, not an established algorithm. Preserve the actual delivered timeline, predecessor-tail conditioning, checkpoint identity and resume semantics; remove exactly one overlap per join with synchronized audio, avoid double trimming, and trim excess end padding. Validate frame counts and audio sync across multi-segment runs. Keep the existing B implementation until a better strategy is demonstrated and tested. No additional LLM call is required for the proposed initial investigation.

## P2 exhaustion recovery

The production pipeline restarts P1 after P2 exhausts its three semantic correction attempts, bypassing the accepted P1 cache and starting a fresh P2 batch. This repeats until acceptance or operator interruption. Explicit P1 bypass is respected: P2 restarts from the authored story instead. Rejection diagnostics are retained. Transport, filesystem, configuration and other unrelated failures remain distinct errors; the standalone stage CLI retains bounded stage behavior.

G4 resume reconciles a known pending prompt ID against the ComfyUI queue and history before collection. Only confirmed absence permits resubmission of the unchanged saved graph; unreachable or malformed responses preserve the checkpoint. Unknown submission outcomes without a durable ID remain fail-closed.
