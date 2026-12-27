"""Official sequential story-to-video pipeline. Stages own their own logic."""
import argparse
from pathlib import Path
import math
import itertools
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
    for n in range(1, references.MAX_IMAGE_REFERENCES + 1):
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


def load_planning_artifacts(args, engine, subjects, implicit_pictures=()):
    """Resolve and validate all required upstream artifacts before creating a run."""
    source = Path(args.planning_run).resolve() if args.planning_run else None
    paths = (
        (source / "beats.json", source / "characters.json", source / "environment.json")
        if source else tuple(map(Path, (engine.BEATS_FILE, engine.CHARACTER_CANON_FILE,
                                        engine.ENVIRONMENT_CANON_FILE)))
    )
    for path in paths:
        if not path.is_file():
            raise ValueError(f"--direct-and-generate requires existing planning artifact: {path}")
    names = [row["name"] for row in engine.parse_subject_registry(subjects).values()]
    def load(path, loader):
        try:
            return loader(path)
        except Exception as exc:
            raise ValueError(f"--direct-and-generate: invalid prerequisite {path}: {exc}") from exc
    beats = load(paths[0], lambda path: planning.parse_beats(references.read(path), args.total_segments)
                 if source else engine.require_existing_beats(str(path), args.total_segments))
    characters = load(paths[1], lambda path: character_initialization.load_artifact(path, names, implicit_pictures=implicit_pictures))
    environment = load(paths[2], environment_initialization.load_artifact)
    return beats, {"characters": characters, "environment": environment}


def collect_inputs(args, engine):
    """Resolve authoring inputs only when initializing a run."""
    duration = float(args.segment_length)
    count = int(args.total_segments)
    quality = float(args.megapixels)
    if not math.isfinite(duration) or duration <= 0 or count <= 0 or not math.isfinite(quality) or quality <= 0:
        raise ValueError("Positive finite duration, count and megapixels required")
    direct = getattr(args, "direct_and_generate", False)
    source_manifest = Path(args.planning_run) / "inputs.json" if direct and args.planning_run else None
    implicit_pictures = {}
    if source_manifest and source_manifest.is_file():
        # A production run already has the exact subject/Picture bindings used
        # to build its canon. Do not silently substitute today's project files.
        saved = references.read(source_manifest)
        if saved.get("version") != 1:
            raise ValueError(f"Unsupported planning input manifest: {source_manifest}")
        story, instructions, subjects = saved["story"], saved["instructions"], saved["subjects"]
        canon, exclusions = saved["canon"], saved["exclusions"]
        authored, pictures = saved["authored"], saved.get("pictures", {})
        implicit_pictures = saved.get("implicit_pictures", {})
        for source in itertools.chain(itertools.chain.from_iterable(authored.values()), pictures.values(),
                                      implicit_pictures.values()):
            path = Path(source["path"])
            if not path.is_file() or references.file_digest(path) != source["sha256"]:
                raise ValueError(f"Missing or changed authored Picture prerequisite: {path}")
        style = engine.normalize_visual_style(args.visual_style if args.style_explicit else saved["style"])
        loras = [list(x) for x in engine.normalize_lora_list(args.lora)] if args.lora_explicit else saved["loras"]
        no_music = args.no_music or saved["no_music"]
    else:
        overrides = engine.configure_reference_image_overrides(args)
        style = engine.normalize_visual_style(args.visual_style)
        if direct and args.story is None:
            raw = engine.load_text_file(engine.STORY_FILE, required=False)
            story, instructions = engine.parse_story_beat_instructions(raw)
        else:
            story, instructions = load_story(args, engine)
        subjects = load_subjects(args, engine)
        canon = engine.load_canonical_data()
        exclusions = engine.load_phrase_exclusions(engine.PHRASE_EXCLUSIONS_FILE)
        loras = [list(x) for x in engine.normalize_lora_list(args.lora)]
        no_music = args.no_music
        # Any authored definition file/CLI text selects explicit mode, even a
        # Picture-only file. Without definitions the supplied slots belong to
        # main characters, but only P4 can decide their names.
        explicit = any(line.strip() and not line.lstrip().startswith("#") for line in subjects.splitlines())
        authored = references.authored_sources(engine, subjects)
        pictures = references.independent_sources(engine, subjects, overrides or {})
        if not explicit:
            implicit_pictures, pictures = pictures, {}
        else:
            import re
            for number in pictures:
                if not re.search(rf"(?im)^\s*<Picture\s+{number}>", subjects):
                    subjects += f"\n<Picture {number}> is an independent authored visual reference."
    existing = bool(args.existing_beats)
    manual = engine.require_existing_beats(engine.BEATS_FILE, count) if existing else None
    reused = None
    if direct:
        manual, reused = load_planning_artifacts(args, engine, subjects, implicit_pictures)
    identity = dict(version=1, story=story, instructions=instructions, subjects=subjects,
                    canon=canon, exclusions=exclusions, duration=duration, count=count,
                    megapixels=quality, steps=args.steps, seed=args.seed, style=style,
                    no_music=no_music, loras=loras, authored=authored, pictures=pictures,
                    bypass=args.skip_story_expansion, existing_beats=manual)
    if implicit_pictures:
        identity["implicit_pictures"] = implicit_pictures
    if reused is not None:
        identity["reused_planning"] = reused
    return identity


def resolve_run(args, engine, identity=None):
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
    if identity is None:
        identity = collect_inputs(args, engine)
    root = Path(args.run_dir).resolve()
    fresh = args.new_run or "reused_planning" in identity
    root = root / (uuid.uuid4().hex if fresh else references.digest(identity)[:24])
    root.mkdir(parents=True, exist_ok=not fresh)
    manifest = root / "inputs.json"
    if manifest.exists():
        if references.read(manifest) != identity:
            raise ValueError("Run inputs changed")
    else:
        references.save(manifest, identity)
    return root, identity


def run(args, engine):
    # Explicit repeats snapshot input once, then independently execute each
    # variant. Normal invocations retain deterministic implicit resume.
    if args.run or not getattr(args, "repeat_requested", False):
        return run_once(args, engine)
    base = collect_inputs(args, engine)
    fresh_args = argparse.Namespace(**{**vars(args), "new_run": True})
    last = None
    indices = itertools.count() if args.repeat == 0 else range(args.repeat)
    for index in indices:
        seed = (base["seed"] + index) % 2**63
        identity = {**base, "seed": seed, "llm_seed": (seed - 1) % engine.MAX_LLM_SEED + 1}
        print(f"Execution {index + 1} (seed {seed})", flush=True)
        last = run_once(fresh_args, engine, identity)
    return last


def run_once(args, engine, identity=None):
    root, identity = resolve_run(args, engine, identity)
    with run_logs(root, engine):
        runtime_config = getattr(engine, "SETTINGS", {}).get("ai_runtime", {})
        provider = getattr(args, "provider", None)
        if provider is not None:
            runtime_config = {**runtime_config, "provider": provider}
        runtime = PipelineRuntime(engine, runtime_config)
        runtime.llm_seed = identity.get("llm_seed")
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
    implicit_pictures = identity.get("implicit_pictures", {})
    manual = identity["existing_beats"]
    if "reused_planning" in identity and manual is None:
        raise ValueError("Direct-and-generate manifest is missing accepted beats")
    steps, seed = identity["steps"], identity["seed"]
    print(f"Run directory: {root}", flush=True)
    context = dict(subjects=subjects, canonical_data=canon, beat_instructions=instructions)
    if manual is None:
        restart = False
        while True:
            try:
                expanded = planning.expand_story(story, duration*count, count, llm_request=engine.ask_llm,
                    path=root/"expanded_story.txt", bypass=identity['bypass'], force=restart, **context)
                messages = planning.build_beats_messages(story, expanded, duration*count, count,
                    phrase_exclusions=exclusions, **context)
                fingerprint = planning.input_hash(messages)
                beat_path = root/"beats.json"
                accepted = None if restart else planning.read_accepted(beat_path, fingerprint)
                if accepted is None:
                    beats = planning.create_beats(messages, count, llm_request=engine.ask_llm,
                        validate=lambda beats: (engine.validate_generated_beat_instructions(beats, instructions)
                            + engine.validate_generated_beat_exclusions(beats, exclusions)),
                        diagnostics_dir=root/"p2_rejections")
                    references.save(beat_path, {"beats":[{"beat_number":n,"beat_text":b} for n,b in enumerate(beats,1)]})
                    planning.save_checkpoint(beat_path, fingerprint)
                else:
                    beats = planning.parse_beats(accepted, count)
                break
            except planning.BeatRetriesExhausted as error:
                restart = True
                print(f"P2 exhausted retries; restarting planning from "
                      f"{'authored story (P1 bypassed)' if identity['bypass'] else 'P1'}: {error}", flush=True)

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
    if "reused_planning" in identity:
        print("Reusing accepted P2/P4/P5 artifacts; skipping P1/P2/P4/P5 inference", flush=True)
        reused = identity["reused_planning"]
        names = [row["name"] for row in engine.parse_subject_registry(subjects).values()]
        characters = character_initialization.validate_artifact(reused["characters"], names, implicit_pictures=implicit_pictures)
        environment = environment_initialization.project_artifact(reused["environment"])
        references.save(root/"characters.json", characters)
        references.save(root/"environment.json", reused["environment"])
    else:
        print("P4: character canon", flush=True)
        characters, _, _ = character_initialization.initialize(story, expanded, beats, subjects, canon,
            authored_names=[row["name"] for row in engine.parse_subject_registry(subjects).values()],
            llm_request=engine.ask_llm, path=root/"characters.json", implicit_pictures=implicit_pictures)
        print("P5: environment canon", flush=True)
        environment = environment_initialization.initialize(story, expanded, beats, subjects, canon,
            visual_style=style, llm_request=engine.ask_llm, path=root/"environment.json")
    subjects = character_initialization.reference_definitions(characters, subjects)
    if implicit_pictures:
        authored = references.assigned_sources(characters, implicit_pictures)
    def direct(on_accepted=None):
        """<summary>Run direction and report whether every beat was accepted.</summary>"""
        return director_sequence.run(beats, characters, environment, subjects, duration, root/"director",
            llm_request=engine.ask_llm, visual_style=style, no_music=identity["no_music"],
            on_accepted=on_accepted) is not None

    print("D1/D3: sequential direction", flush=True)
    if args.prompts_only:
        if direct():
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
            if (not manifest_path.exists() or number == 1
                    or len(references.read(manifest_path).get("assets", {})) < len(plan["jobs"])):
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

    if runtime.provider == "local":
        # Finish all Strata work before acquiring the GPU for the full render.
        if not direct():
            return root
        render_accepted(count)
    elif runtime.parallel:
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="render") as pool:
            pending = []
            def publish(number):
                for future in pending:
                    if future.done():
                        future.result()
                pending.append(pool.submit(render_accepted, number))
            try:
                complete = direct(publish)
                for future in pending:
                    future.result()
            except BaseException:
                # Stop queued work. The active prefix can finish and commit
                # before the executor/GPU lease/run logs are closed.
                for future in pending:
                    future.cancel()
                raise
        if not complete:
            return root
    else:
        if not direct(render_accepted):
            return root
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
    parser.add_argument("--settings", metavar="PATH",
                        help="Load this settings file (default: settings.json beside minimax.py)")
    parser.add_argument("--provider", choices=("local", "remote"),
                        help="Override the AI provider from settings for this run")
    parser.add_argument("segment_length", type=float, nargs="?")
    parser.add_argument("total_segments", type=int, nargs="?")
    parser.add_argument("megapixels", type=float, nargs="?", default=None)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--new", dest="new_run", action="store_true")
    source.add_argument("--existing", dest="existing_beats", action="store_true")
    source.add_argument("--direct-and-generate", action="store_true",
                        help="Reuse accepted beats and canon; start fresh at D1/D3 and render")
    parser.add_argument("--planning-run", metavar="PATH",
                        help="Read beats.json, characters.json and environment.json from this run")
    parser.add_argument("--repeat", type=int, metavar="N",
                        help="Run N fresh variants with distinct seeds; 0 repeats until Ctrl+C")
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
    parser.add_argument("--prompts-only", action="store_true",
                        help="Generate and validate all prompts without rendering video")
    parser.add_argument("--test-prompt-generation", dest="prompts_only",
                        action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--director-only", action="store_true")
    parser.add_argument("--lora", action="append", default=None, type=engine.parse_lora_spec)
    parser.add_argument("--lora_dir", default=engine.LORA_DIRECTORY)
    for n in range(1, references.MAX_IMAGE_REFERENCES + 1):
        parser.add_argument(f"--image{n}")
        parser.add_argument(f"--subject{n}", metavar="TEXT",
                            help=f"Definition of Subject {n}, including explicit Picture binding if needed")
    args = parser.parse_args(argv)
    args.style_explicit = args.visual_style is not None
    args.lora_explicit = args.lora is not None
    args.repeat_requested = args.repeat is not None
    args.repeat = 1 if args.repeat is None else args.repeat
    if args.repeat < 0:
        parser.error("--repeat must be nonnegative")
    if args.planning_run and not args.direct_and_generate:
        parser.error("--planning-run requires --direct-and-generate")
    if args.planning_run and (args.story is not None or any(
            getattr(args, f"{kind}{n}") is not None for kind in ("image", "subject")
            for n in range(1, references.MAX_IMAGE_REFERENCES + 1))):
        parser.error("--planning-run reuses saved authoring inputs; do not supply story, Subjects or Pictures")
    if args.direct_and_generate and (args.generate_beats is not None or args.generate_prompts is not None
                                     or args.prompts_only or args.director_only or args.skip_story_expansion):
        parser.error("--direct-and-generate requires D1/D3 and full rendering")
    if args.repeat_requested and (args.generate_beats is not None or args.generate_prompts is not None
                                  or args.prompts_only or args.director_only):
        parser.error("--repeat requires a full rendering run")
    try:
        inline_subjects(args)
    except ValueError as exc:
        parser.error(str(exc))
    if args.story is not None and not args.story.strip():
        parser.error("--story must not be empty")
    if args.run:
        if (args.new_run or args.existing_beats or args.direct_and_generate or args.repeat_requested or args.story is not None or
                inline_subjects(args) is not None or any(getattr(args, f"image{n}") is not None
                    for n in range(1, references.MAX_IMAGE_REFERENCES + 1)) or
                any(value is not None for value in (args.segment_length, args.total_segments, args.megapixels,
                    args.steps, args.seed, args.visual_style, args.lora, args.generate_beats, args.generate_prompts)) or
                args.skip_story_expansion or args.no_music or args.director_only):
            parser.error("--run restores saved inputs; do not supply authoring arguments")
        args.beats_only = False
        return args
    args.megapixels = engine.DEFAULT_GENERATED_PROMPT_MEGAPIXELS if args.megapixels is None else args.megapixels
    args.steps = engine.DEFAULT_GENERATED_PROMPT_STEPS if args.steps is None else args.steps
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
    args.prompts_only = bool(args.generate_prompts or args.prompts_only or args.director_only)
    if args.director_only:
        args.existing_beats = True
    if args.run and args.new_run:
        parser.error("--run and --new cannot be combined")
    return args
