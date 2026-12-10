# MiniMax H3 Director

Sequential story-to-video pipeline using local LLM and ComfyUI. Configure service paths and model profiles in `settings.json`; author inputs using the example story, subjects and canonical data files. FFmpeg and ffprobe are required for rendering.

## Generate

```bash
python minimax.py 8 6 --new
```

Alternatively, supply the story directly without editing the input file:

```bash
python minimax.py 8 6 --new --story "A traveler discovers a hidden village in the forest."
```

Inline story text overrides `story.txt` for that run, does not modify it, and is recorded in the run's input manifest. To resume, supply the same inline story and other settings with `--run PATH` instead of `--new`. Optional subject, canon and exclusion files still apply if populated.

Arguments are clip seconds, clip count, optional megapixels (default 0.2). Six sampling steps by default. Use `--image1 PATH` through `--image6 PATH` for authored Picture identities. `--existing` reads the saved beats exactly; `--skip-story-expansion` bypasses P1. `--test-prompt-generation` stops after D1/D3. `--generate-beats COUNT SECONDS` writes beats only.

The CLI prints the run directory under `data/runs`. Final video is `final.mp4` there. Resume with the same arguments without `--new` and `--run PATH` pointing to the printed directory. Without either flag, matching inputs select a deterministic directory. Run checkpoints retain source inputs, accepted prompts, reference assets, job identities and segment hashes.

The official pipeline is `pipeline.py`; stage modules own planning, direction, references, graph assembly, execution, checkpoints and stitching. Shared backend helpers remain in `minimax.py` pending extraction. The previous desktop UI and legacy repair/refresh/saved-prompt modes are not migrated to the new CLI. See `docs/THE_GREAT_REARCHITECTURING.md` and `docs/HANDOFF.md`.
