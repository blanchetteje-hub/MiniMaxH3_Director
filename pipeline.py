"""Official sequential story-to-video pipeline. Stages own their own logic."""
import argparse
from pathlib import Path
import math
import uuid
from run_logging import run_logs
from pipeline_runtime import PipelineRuntime
from concurrent.futures import ThreadPoolExecutor

import narrative_planning as planning
import character_initialization
import environment_initialization
import director_sequence
from rendering import references, workflows, sequence, stitching
from rendering.renderer import Renderer


def load_story(args, engine):
    """Resolve inline input before file fallback; keep the shared story parser."""
    raw = args.story if args.story is not None else engine.load_text_file(engine.STORY_FILE)
    if not raw.strip():
        raise ValueError("Story must not be empty")
    return engine.parse_story_beat_instructions(raw)


def inline_subjects(args):
    """Normalize numbered CLI definitions into the existing H3 text contract."""
    definitions = []
    for n in range(1, 7):
        value = getattr(args, f"subject{n}", None)
        if value is not None:
            value = value.strip()
            if not value:
                raise ValueError(f"--subject{n} must not be empty")
            definitions.append(f"<Subject {n}> is {value}")
    return "\n".join(definitions) if definitions else None


def load_subjects(args, engine, saved=None):
    inline = inline_subjects(args)
    if inline is not None:
        return inline
    if saved is not None:
        return saved["subjects"]
    return engine.load_text_file(engine.SUBJECT_DEFINITIONS_FILE, required=False)


def collect_inputs(args, engine):
    """Resolve authoring inputs only when initializing a run."""
    duration = float(args.segment_length)
    count = int(args.total_segments)
    quality = float(args.megapixels)
    if not math.isfinite(duration) or duration <= 0 or count <= 0 or not math.isfinite(quality) or quality <= 0:
        raise ValueError("Positive finite duration, count and megapixels required")
    overrides = engine.configure_reference_image_overrides(args)
    style = engine.normalize_visual_style(args.visual_style)
    story, instructions = load_story(args, engine)
    subjects = load_subjects(args, engine)
    canon = engine.load_canonical_data()
    exclusions = engine.load_phrase_exclusions(engine.PHRASE_EXCLUSIONS_FILE)
    loras = [list(x) for x in engine.normalize_lora_list(args.lora)]
    # Authored reference inputs are resolved before expensive planning.
    authored = references.authored_sources(engine, subjects)
    pictures = references.independent_sources(engine, subjects, overrides or {})
    import re
    for number in pictures:
        if not re.search(rf"(?im)^\s*<Picture\s+{number}>", subjects):
            subjects += f"\n<Picture {number}> is an independent authored visual reference."
    existing = bool(args.existing_beats)
    manual = engine.require_existing_beats(engine.BEATS_FILE, count) if existing else None
    return dict(version=1, story=story, instructions=instructions, subjects=subjects,
                    canon=canon, exclusions=exclusions, duration=duration, count=count,
                    megapixels=quality, steps=args.steps, seed=args.seed, style=style,
                    no_music=args.no_music, loras=loras, authored=authored, pictures=pictures,
                    bypass=args.skip_story_expansion, existing_beats=manual)


def resolve_run(args, engine):
    """The persisted manifest is authoritative for explicit resumes."""
    if args.run:
        root = Path(args.run).resolve()
        manifest = root / "inputs.json"
        if not manifest.is_file():
            raise ValueError("Resume directory has no inputs.json")
        identity = references.read(manifest)
        if identity.get("version") != 1:
            raise ValueError("Unsupported run input version")
        return root, identity
    identity = collect_inputs(args, engine)
    root = Path(args.run_dir).resolve()
    root = root / (uuid.uuid4().hex if args.new_run else references.digest(identity)[:24])
    root.mkdir(parents=True, exist_ok=True)
    manifest = root / "inputs.json"
    if manifest.exists():
        if references.read(manifest) != identity:
            raise ValueError("Run inputs changed")
    else:
        references.save(manifest, identity)
    return root, identity


def run(args, engine):
    root, identity = resolve_run(args, engine)
    with run_logs(root, engine):
        runtime = PipelineRuntime(engine, getattr(engine, "SETTINGS", {}).get("ai_runtime", {}))
        previous = getattr(engine, "ACTIVE_PIPELINE_RUNTIME", None)
        engine.ACTIVE_PIPELINE_RUNTIME = runtime
        try:
            return execute_run(args, engine, root, identity, runtime)
        finally:
            engine.ACTIVE_PIPELINE_RUNTIME = previous


def execute_run(args, engine, root, identity, runtime):
    duration, count, quality = identity["duration"], identity["count"], identity["megapixels"]
    story, instructions, subjects = identity["story"], identity["instructions"], identity["subjects"]
    canon, exclusions = identity["canon"], identity["exclusions"]
    style, loras, authored = identity["style"], identity["loras"], identity["authored"]
    manual = identity["existing_beats"]
    steps, seed = identity["steps"], identity["seed"]
    print(f"Run directory: {root}", flush=True)
    context = dict(subjects=subjects, canonical_data=canon, beat_instructions=instructions)
    if manual is None:
        expanded = planning.expand_story(story, duration*count, count, llm_request=engine.ask_llm,
            path=root/"expanded_story.txt", bypass=identity['bypass'], **context)
        messages = planning.build_beats_messages(story, expanded, duration*count, count,
            phrase_exclusions=exclusions, **context)
        fingerprint = planning.input_hash(messages)
        beat_path = root/"beats.json"
        accepted = planning.read_accepted(beat_path, fingerprint)
        if accepted is None:
            beats = planning.create_beats(messages, count, llm_request=engine.ask_llm)
            issues = engine.validate_generated_beat_instructions(beats, instructions)
            issues += engine.validate_generated_beat_exclusions(beats, exclusions)
            if issues:
                raise planning.PlanningError("; ".join(issues))
            references.save(beat_path, {"beats":[{"beat_number":n,"beat_text":b} for n,b in enumerate(beats,1)]})
            planning.save_checkpoint(beat_path, fingerprint)
        else:
            beats = planning.parse_beats(accepted, count)
    else:
        expanded = story
        beats = manual
        issues = engine.validate_generated_beat_exclusions(beats, exclusions)
        if issues:
            raise planning.PlanningError("; ".join(issues))
        references.save(root/"beats.json", {"beats":[{"beat_number":n,"beat_text":b} for n,b in enumerate(beats,1)]})
    if args.beats_only:
        planning._atomic_text(engine.BEATS_FILE, "\n".join(beats)+"\n")
        print(f"P2 complete: {root}/beats.json")
        return root
    print("P4: character canon", flush=True)
    characters, _, _ = character_initialization.initialize(story, expanded, beats, subjects, canon,
        authored_names=[row["name"] for row in engine.parse_subject_registry(subjects).values()],
        llm_request=engine.ask_llm, path=root/"characters.json")
    print("P5: environment canon", flush=True)
    environment = environment_initialization.initialize(story, expanded, beats, subjects, canon,
        visual_style=style, llm_request=engine.ask_llm, path=root/"environment.json")
    def direct(on_accepted=None):
        director_sequence.run(beats, characters, environment, subjects, duration, root/"director",
            llm_request=engine.ask_llm, visual_style=style, no_music=identity["no_music"],
            on_accepted=on_accepted)

    print("D1/D3: sequential direction", flush=True)
    if args.prompts_only:
        direct()
        print(f"Director complete: {root}/director")
        return root
    engine.validate_runtime_environment()
    engine.verify_global_loras(loras, args.lora_dir)
    engine.configure_reference_image_overrides(argparse.Namespace())
    signatures = {mode: references.digest(engine.load_workflow(path)) for mode, path in
        (("initial", engine.INITIAL_WORKFLOW_FILE), ("append", engine.APPEND_WORKFLOW_FILE))}
    manifest_path = root/"references"/"manifest.json"
    jobs_path = root/"jobs.json"
    packages = root/"render_packages"
    packages.mkdir(exist_ok=True)
    renderer = Renderer(engine)

    def render_accepted(number):
        # One consumer owns G1/G2/G3/G4; GPU lease includes submission and collection.
        with runtime.comfy_session():
            print(f"G1/G2/G3/G4: resolving and rendering accepted prefix {number}", flush=True)
            plan = references.plan(characters, environment, visual_style=style, megapixels=quality,
                steps=steps, seed=seed, authored=authored, pictures=identity.get("pictures", {}), loras=loras,
                backend_signature=signatures["initial"])
            if not manifest_path.exists() or number == 1:
                references.execute(plan, manifest_path.parent, references.ComfyBackend(engine))
            package = workflows.plan_jobs(root/"director", manifest_path,
                duration=duration, megapixels=quality, steps=steps, seed=seed, loras=loras,
                parse_registry=engine.parse_subject_registry, expected_count=count,
                workflow_signatures=signatures, accepted_count=number)
            # Keep every prefix by content hash so a crash between checkpoint and
            # jobs.json publication cannot lose the checkpoint's source package.
            package_hash = references.digest(package)
            references.save(packages/(package_hash + ".json"), package)
            checkpoint_path = root/"segments"/"checkpoint.json"
            previous_package = None
            if checkpoint_path.exists():
                checkpoint = references.read(checkpoint_path)
                prior_hash = checkpoint["package_sha256"]
                prior_path = packages/(prior_hash + ".json")
                if prior_path.exists():
                    previous_package = references.read(prior_path)
                elif jobs_path.exists():
                    previous_package = references.read(jobs_path)
                if previous_package is not None and len(previous_package["jobs"]) > number:
                    if (references.digest(previous_package) != prior_hash
                            or previous_package["jobs"][:number] != package["jobs"]
                            or previous_package["director_input_sha256"] != package["director_input_sha256"]):
                        raise ValueError("Accepted render prefix changed")
                    return
            sequence.run(package, root/"segments", renderer, previous_package=previous_package)
            references.save(jobs_path, package)

    if runtime.parallel:
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="render") as pool:
            pending = []
            def publish(number):
                for future in pending:
                    if future.done():
                        future.result()
                pending.append(pool.submit(render_accepted, number))
            direct(publish)
            for future in pending:
                future.result()
    else:
        direct(render_accepted)
    package = references.read(jobs_path)
    print("G5: final assembly", flush=True)
    clips = stitching.accepted_clips(package, root/"segments")
    result = stitching.assemble(clips, root/"final.mp4")
    references.save(root/"final.assembly.json", dict(version=1, package_sha256=references.digest(package),
        segments=[dict(file=str(p), duration=d, sha256=references.file_digest(p)) for p,d in clips], result=result))
    print(f"Completed video: {root}/final.mp4", flush=True)
    return root


def parse_args(engine, argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("segment_length", type=float, nargs="?")
    parser.add_argument("total_segments", type=int, nargs="?")
    parser.add_argument("megapixels", type=float, nargs="?", default=None)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--new", dest="new_run", action="store_true")
    source.add_argument("--existing", dest="existing_beats", action="store_true")
    parser.add_argument("--story", metavar="TEXT", help="Inline story text; overrides story.txt for this run")
    parser.add_argument("--skip-story-expansion", action="store_true")
    parser.add_argument("--steps", type=int, default=None)
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--visual-style", default=None)
    parser.add_argument("--no-music", action="store_true")
    parser.add_argument("--run-dir", default="data/runs")
    parser.add_argument("--run", help="Resume the exact printed run directory")
    parser.add_argument("--generate-beats", nargs=2, type=float, metavar=("COUNT","SECONDS"))
    parser.add_argument("--generate-prompts", type=int)
    parser.add_argument("--test-prompt-generation", action="store_true")
    parser.add_argument("--director-only", action="store_true")
    parser.add_argument("--lora", action="append", default=None, type=engine.parse_lora_spec)
    parser.add_argument("--lora_dir", default=engine.LORA_DIRECTORY)
    for n in range(1,7):
        parser.add_argument(f"--image{n}")
        parser.add_argument(f"--subject{n}", metavar="TEXT",
                            help=f"Definition of Subject {n}, including explicit Picture binding if needed")
    args = parser.parse_args(argv)
    try:
        inline_subjects(args)
    except ValueError as exc:
        parser.error(str(exc))
    if args.story is not None and not args.story.strip():
        parser.error("--story must not be empty")
    if args.run:
        if (args.new_run or args.existing_beats or args.story is not None or
                inline_subjects(args) is not None or any(getattr(args, f"image{n}") is not None for n in range(1, 7)) or
                any(value is not None for value in (args.segment_length, args.total_segments, args.megapixels,
                    args.steps, args.seed, args.visual_style, args.lora, args.generate_beats, args.generate_prompts)) or
                args.skip_story_expansion or args.no_music or args.director_only):
            parser.error("--run restores saved inputs; do not supply authoring arguments")
        args.beats_only = False
        args.prompts_only = args.test_prompt_generation
        return args
    args.megapixels = engine.DEFAULT_GENERATED_PROMPT_MEGAPIXELS if args.megapixels is None else args.megapixels
    args.steps = 6 if args.steps is None else args.steps
    args.seed = 1 if args.seed is None else args.seed
    args.visual_style = engine.DEFAULT_VISUAL_STYLE if args.visual_style is None else args.visual_style
    args.lora = [] if args.lora is None else args.lora
    if args.generate_beats:
        count, duration = args.generate_beats
        if not math.isfinite(count) or count != int(count):
            parser.error("Beat count must be an integer")
        args.total_segments, args.segment_length = int(count), duration
    if args.generate_prompts:
        if args.total_segments is not None and args.total_segments != args.generate_prompts:
            parser.error("Prompt count must match segment count")
        args.total_segments = args.generate_prompts
        if args.segment_length is None:
            args.segment_length = engine.DEFAULT_GENERATED_PROMPT_SEGMENT_LENGTH
    if args.segment_length is None or args.total_segments is None:
        parser.error("segment_length and total_segments are required")
    if args.steps <= 0 or not 0 <= args.seed < 2**63:
        parser.error("Invalid steps or seed")
    args.beats_only = args.generate_beats is not None
    args.prompts_only = bool(args.generate_prompts or args.test_prompt_generation or args.director_only)
    if args.director_only:
        args.existing_beats = True
    if args.run and args.new_run:
        parser.error("--run and --new cannot be combined")
    return args
