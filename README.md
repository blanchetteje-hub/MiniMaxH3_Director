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

Arguments are clip seconds, clip count, optional megapixels (default 0.2). Six sampling steps by default. Use `--image1 PATH` through `--image6 PATH` for authored Picture identities. `--existing` reads the saved beats exactly; `--skip-story-expansion` bypasses P1. `--test-prompt-generation` stops after D1/D3. `--generate-beats COUNT SECONDS` writes beats only.

The CLI prints the run directory under `data/runs`. Final video is `final.mp4` there. Resume with `--run PATH` pointing to the printed directory. Without either flag, matching inputs select a deterministic directory. Run checkpoints retain source inputs, accepted prompts, reference assets, job identities and segment hashes.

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
