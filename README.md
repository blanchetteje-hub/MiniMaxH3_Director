# MiniMax H3 Director

Sequential story-to-video pipeline using local LLM and ComfyUI. Configure service paths and model profiles in `settings.json`; author inputs using the example story, subjects and canonical data files. FFmpeg and ffprobe are required for rendering.

## Strata authentication

Copy `auth.example.json` to `auth.json` in the repository root and fill in the API keys for your remote and local Strata instances. The actual file is gitignored. Leave a key empty if that endpoint does not require authentication. The runtime reads this file once per run, independent of the working directory. It overrides corresponding key settings and sends each configured key as an HTTP Bearer token, including direct remote requests when managed failover is disabled.

## Generate

```bash
python minimax.py 8 6 --new
```

Alternatively, supply the story directly without editing the input file:

```bash
python minimax.py 8 6 --new --story "A traveler discovers a hidden village in the forest."
```

Inline story text overrides `story.txt` for that run, does not modify it, and is recorded in the run's input manifest. To resume, use `python minimax.py --run PATH` without authoring overrides. Optional subject, canon and exclusion files still apply if populated.

Arguments are clip seconds, clip count, optional megapixels (default 0.2). Four sampling steps by default (configured in `settings.json`; override with `--steps`). Use `--image1 PATH` through `--image6 PATH` for authored Picture identities. `--existing` reads the saved beats exactly; `--skip-story-expansion` bypasses P1. `--test-prompt-generation` stops after D1/D3. `--generate-beats COUNT SECONDS` writes beats only.

The CLI prints the run directory under `data/runs`. Final video is `final.mp4` there. Resume with `--run PATH` pointing to the printed directory. Without either flag, matching inputs select a deterministic directory. Run checkpoints retain source inputs, accepted prompts, reference assets, job identities and segment hashes.

### Subject and Picture ownership

When no Subject/Picture definitions are supplied (no nonblank `subjects.txt` or inline `--subjectN`), P4 discovers the main characters from the story. It assigns supplied `--imageN` identity references in ascending image-slot order to main characters in order of first narrative introduction. For example, if Susie is introduced first and John second, `--image1 susie.png --image2 john.png` binds the two images to those characters. Sparse image slots are allowed. Remaining characters get generated references. If images outnumber eligible main characters, P4 fails rather than guessing or creating extra identities.

For incidental images, opening frames, objects, environments or manually chosen character associations, provide explicit definitions in `subjects.txt` (or inline Subject definitions). A Picture declaration alone is not a Subject. Explicit ownership is never replaced by implicit assignment.

Implicit associations are saved as `picture_assignments` in `characters.json`; the run manifest holds the corresponding image paths and hashes. Resuming or using `--direct-and-generate --planning-run PATH` reuses those bindings without another P4 request. For standalone P4 generation, pass `--picture-slots 1 2` with no explicit definitions and save to the configured character canon path; use matching image slots when directly generating. If an older failed run used the legacy Picture-to-Subject fallback, rerun the original CLI command to create a new manifest rather than resuming the old inputs.

### Direct and generate

Skip P1, P2, P4 and P5 inference and start a fresh run at D1/D3, followed by all G1–G5 rendering stages:

```bash
python minimax.py 8 6 --direct-and-generate
python minimax.py 8 6 --direct-and-generate --planning-run data/runs/PREVIOUS_RUN
```

Without `--planning-run`, the required inputs are `data/beats.txt`, `data/character_canon.json` and `data/environment_canon.json` (configured project paths). Generate the canon artifacts using the standalone P4/P5 stage commands with `--output`, or use a previous production run via `--planning-run PATH`. The latter reads its `beats.json`, `characters.json` and `environment.json` and, if present, its `inputs.json` to preserve authoring context, Subject/Picture bindings, style, LoRAs and music preference. Style and LoRAs can be overridden explicitly. Standalone artifacts use the current project authoring inputs and CLI options.

All three planning artifacts must exist and pass their current stage validators, and the beat count must match the requested segment count. No missing or malformed canon is regenerated. The source files are not modified; validated artifacts are snapshotted in the new run, which can be resumed normally using `--run PATH`. Direction and rendering always start fresh, even when the supplied seed matches a previous run.

### Repeat variants

```bash
python minimax.py 8 6 --repeat 3 --seed 42
python minimax.py 8 6 --direct-and-generate --planning-run data/runs/PREVIOUS_RUN --repeat 3
python minimax.py 8 6 --direct-and-generate --planning-run data/runs/PREVIOUS_RUN --repeat 0
```

`--repeat N` runs the selected full generation pipeline N times (default: one execution). An explicit repeat, even `--repeat 1`, creates fresh isolated run directories. Seeds advance from `--seed` (default 1); each variant records its render seed and corresponding provider-range LLM seed while retaining the configured sampling profiles. The source authoring inputs are resolved once per batch. `--repeat 0` runs until Ctrl+C; on interruption no new variant starts, queued render work is cancelled, and active parallel render work is allowed to settle before logs and GPU leases close. The CLI exits with status 130; completed variants and durable checkpoints remain available. Already-submitted ComfyUI jobs are not forcibly cancelled.

Repeat is incompatible with explicit resume and partial-stage modes. A failed variant stops the batch rather than silently skipping the failure. Without `--repeat` or `--direct-and-generate`, the ordinary implicit-resume behavior is unchanged.

The official pipeline is `pipeline.py`: P1 story expansion, P2 beat planning, P4 character canon, P5 environment canon, then D1 direction and D3 validation per beat. G1–G5 handle references, render jobs, ComfyUI execution, checkpoints and stitching. Remote mode can render accepted beats concurrently; configured AI runtime arbitrates local fallback and GPU access. Stage modules own prompts, parsing and validation; `minimax.py` is the CLI and shared backend. No model-specific formatter is in the active path. Structured stages share a conservative deterministic JSON syntax decoder; schema and semantic validation remain stage-owned. P1 returns plain prose.

Existing beats are plain text (optional consecutive numbering); old phase and per-beat LoRA directives are retired. Use CLI `--lora` instead. Old UI, repair/refresh graphs, prompt salvage, and superseded tests are archived under `legacy/`. See `docs/ARCHITECTURE.md`.

Run the active tests with `python -m pytest` after installing dependencies and pytest.

## Production qualification

The permanent five-scenario live suite runs real Strata and ComfyUI production, checks durable artifacts and measures scheduling. It is separate from the fast unit suite.

```bash
python -m qualification list
python -m qualification run --campaign smoke --case Q1
```

For the full 60-second release gate, managed failover and deterministic crash/resume tests, see [Production qualification](docs/PRODUCTION_QUALIFICATION.md). Results are retained under `data/qualification/` (gitignored). A passing unit suite does not imply live production qualification.
