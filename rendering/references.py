"""G1: prepare immutable visual references from accepted P4/P5 canon.

No Director, LLM, segment rendering or H3 Picture binding. The backend owns
ComfyUI mechanics; the manifest owns asset identity and completed work.
"""
import argparse
import hashlib
import json
import math
from pathlib import Path
import shutil
import tempfile
import os

MAX_IMAGE_REFERENCES = 9


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     allow_nan=False).encode("utf-8")).hexdigest()


def file_digest(path):
    with Path(path).open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def save(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     delete=False) as handle:
        temporary = Path(handle.name)
        try:
            json.dump(value, handle, indent=2, ensure_ascii=False, allow_nan=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def text(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be nonempty text")
    return value.strip()


def plan(characters, environment, *, visual_style, megapixels, steps, seed,
         authored=None, pictures=None, loras=(), backend_signature=""):
    """Pure reference plan. Authored assets are identity sources, not slot IDs."""
    if type(megapixels) not in (int, float) or not math.isfinite(megapixels) or megapixels <= 0:
        raise ValueError("megapixels must be positive")
    if type(steps) is not int or steps <= 0:
        raise ValueError("steps must be a positive integer")
    if type(seed) is not int or not 0 <= seed < 2**63:
        raise ValueError("seed must be a nonnegative signed 64-bit integer")
    style = text(visual_style, "visual_style")
    rows = characters["characters"]
    if not isinstance(rows, list):
        raise ValueError("characters must be an array")
    sources = {name.casefold(): source for name, source in (authored or {}).items()}
    if len(sources) != len(authored or {}):
        raise ValueError("Duplicate authored identity names")
    jobs = []
    names = set()

    def add(kind, name, description, identity_sources):
        spec = dict(kind=kind, name=name, description=description,
                    identity_sources=identity_sources, visual_style=style,
                    megapixels=megapixels, steps=steps, loras=list(loras),
                    backend_signature=backend_signature)
        # Seed is stable across interrupted runs and unrelated cast ordering.
        spec["seed"] = int(digest([seed, spec])[:16], 16) % (2**63 - 1) + 1
        jobs.append({"id": digest(spec), **spec})

    if "backgrounds" in environment:
        for background in environment["backgrounds"]:
            name, description = background.split(" | ", 1)
            add("location", text(name, "background name"),
                f"{name} | {text(description, 'background description')}", [])
    else:
        add("location", text(environment["starting_location"], "location name"),
            text(environment["setting_description"], "setting description"), [])
    for row in rows:
        name = text(row["name"], "character name")
        key = name.casefold()
        if key in names:
            raise ValueError(f"Duplicate character: {name}")
        names.add(key)
        # P4 already owns appearance and clothing. Preserve every visual fact,
        # including species, without deriving wardrobe or parsing action prose.
        facts = [f"{field.replace('_', ' ')}: {value}" for field, value in row.items()
                 if field != "name"]
        description = name + ". " + "; ".join(facts) + "."
        identities = sources.get(key, [])
        if not isinstance(identities, list):
            raise ValueError("Authored identity sources must be a list")
        if len(identities) > 1:
            raise ValueError(f"{name}: current character-reference workflow supports one authored identity image; refusing to silently discard additional images")
        add("character", name, description, identities)
    if set(sources) - names:
        raise ValueError("Authored identity not in accepted character canon")
    for number, source in sorted((pictures or {}).items(), key=lambda pair: int(pair[0])):
        add("picture", f"Picture {number}", "Independent authored visual reference", [source])
    return {"version": 1, "jobs": jobs}


def execute(reference_plan, directory, backend):
    """Commit each verified asset independently; do not retry or overwrite plans."""
    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    manifest_path = directory / "manifest.json"
    fingerprint = digest(reference_plan)
    if manifest_path.exists():
        manifest = read(manifest_path)
        if manifest.get("plan_sha256") != fingerprint or manifest.get("plan") != reference_plan:
            raise ValueError("Reference inputs changed; choose a new output directory")
    else:
        manifest = {"version": 1, "plan_sha256": fingerprint,
                    "plan": reference_plan, "assets": {}}
        save(manifest_path, manifest)
    for job in reference_plan["jobs"]:
        job_id = job["id"]
        if job_id in manifest["assets"]:
            result = manifest["assets"][job_id]
            path = directory / result["file"]
            if not path.is_file() or file_digest(path) != result["sha256"]:
                raise ValueError(f"Completed reference changed or is missing: {path}")
            backend.verify(job, path)
            continue
        suffix = ".mp4" if job["kind"] == "location" else ".png"
        destination = directory / (job_id + suffix)
        if job["kind"] == "location" and destination.is_file():
            # Recover an orbit published just before an interrupted manifest write.
            backend.verify(job, destination)
            checksum = file_digest(destination)
        else:
            print(f"G1: {job['kind']} — {job['name']}", flush=True)
            # Backend writes a temporary output; only verified media becomes accepted.
            with tempfile.TemporaryDirectory(dir=directory) as temp:
                candidate = Path(temp) / ("reference" + suffix)
                if job["kind"] in ("character", "picture") and job["identity_sources"]:
                    source = job["identity_sources"][0]
                    if file_digest(source["path"]) != source["sha256"]:
                        raise ValueError("Authored identity source changed")
                    # Keep authored pixels; encode as PNG for the existing asset contract.
                    from PIL import Image
                    with Image.open(source["path"]) as image:
                        image.save(candidate, format="PNG")
                else:
                    backend.render(job, candidate)
                backend.verify(job, candidate)
                checksum = file_digest(candidate)
                os.replace(candidate, destination)
        manifest["assets"][job_id] = {"kind": job["kind"], "name": job["name"],
                                       "file": destination.name, "sha256": checksum}
        save(manifest_path, manifest)
    return manifest


class ComfyBackend:
    """Narrow adapter around existing graph preparation and media primitives."""
    def __init__(self, engine):
        self.engine = engine

    def render(self, job, destination):
        e = self.engine
        options = dict(steps=job["steps"], loras=job["loras"], noise_seed=job["seed"])
        if job["kind"] == "location":
            workflow = e.prepare_location_reference_workflow(
                job["description"], job["megapixels"], **options)
        else:
            identity = ""
            if job["identity_sources"]:
                source = job["identity_sources"][0]
                if file_digest(source["path"]) != source["sha256"]:
                    raise ValueError("Authored identity source changed")
                identity = source["image_name"]
            workflow = e.prepare_character_reference_workflow(
                job["description"], job["megapixels"], identity_image_name=identity,
                visual_style=job["visual_style"], **options)
        prompt_id = e.queue_workflow(workflow, max_retries=1)
        video = e.get_video_path(e.wait_for_completion(prompt_id), workflow)
        if job["kind"] == "location":
            shutil.copyfile(video, destination)
            e.strip_video_audio(str(destination))
        else:
            count = e.get_video_frame_count(video)
            frame = min(count - 1, round(e.CHARACTER_REFERENCE_SAMPLE_SECONDS * e.FRAME_RATE))
            e.extract_video_frame(video, destination.name, input_directory=str(destination.parent),
                                  frame_index=frame, error_label="G1 character reference")

    def verify(self, job, path):
        if not path.is_file() or path.stat().st_size == 0:
            raise ValueError(f"Missing or empty reference: {path}")
        if job["kind"] == "location":
            self.engine.get_video_resolution(str(path))
            self.engine.get_video_frame_count(str(path))
        else:
            from PIL import Image
            with Image.open(path) as image:
                image.verify()


def authored_sources(engine, references):
    """Resolve explicitly owned authored Pictures, never infer ownership from order."""
    registry = engine.parse_subject_registry(references)
    sources = {}
    owners = {}
    for record in registry.values():
        name = record["name"]
        for number in record.get("picture_ids", []):
            if number in owners and owners[number] != name:
                raise ValueError(f"Picture {number} has ambiguous character ownership")
            owners[number] = name
            image = engine.subject_identity_reference_image({"picture_id": number, "name": name})
            if not image:
                raise ValueError(f"No configured identity image for Picture {number} ({name})")
            path, error = engine._validate_comfy_input_image(image, engine.COMFY_INPUT)
            if error:
                raise ValueError(f"Invalid authored identity for {name}: {error}")
            sources.setdefault(name, []).append({"image_name": image, "path": path,
                                                  "sha256": file_digest(path)})
    return sources


def assigned_sources(characters, pictures):
    """Project P4's persisted ownership into G1 identity inputs, never infer it."""
    from character_initialization import validate_artifact
    validate_artifact(characters, implicit_pictures=pictures)
    result = {}
    for number, name in characters.get("picture_assignments", {}).items():
        source = pictures[number]
        path = Path(source["path"])
        if not path.is_file() or file_digest(path) != source["sha256"]:
            raise ValueError(f"Missing or changed implicit Picture {number}: {path}")
        result[name] = [source]
    return result


def main():
    import minimax as engine

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--characters", default=engine.CHARACTER_CANON_FILE)
    parser.add_argument("--environment", default=engine.ENVIRONMENT_CANON_FILE)
    parser.add_argument("--subjects", default=engine.SUBJECT_DEFINITIONS_FILE)
    parser.add_argument("--output-dir", default="data/render_references")
    parser.add_argument("--visual-style", default=engine.DEFAULT_VISUAL_STYLE)
    parser.add_argument("--megapixels", type=float, default=engine.DEFAULT_GENERATED_PROMPT_MEGAPIXELS)
    parser.add_argument("--steps", type=int, default=engine.DEFAULT_GENERATED_PROMPT_STEPS)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--lora", action="append", type=engine.parse_lora_spec, default=[])
    for number in range(1, MAX_IMAGE_REFERENCES + 1):
        parser.add_argument(f"--image{number}")
    parser.add_argument("--preview", action="store_true")
    args = parser.parse_args()
    overrides = engine.configure_reference_image_overrides(args)
    references = engine.load_text_file(args.subjects, required=False)
    style = engine.normalize_visual_style(args.visual_style)
    characters = read(args.characters)
    authored = authored_sources(engine, references)
    pictures = independent_sources(engine, references, overrides)
    if characters.get("picture_assignments"):
        from character_initialization import reference_definitions
        reference_definitions(characters, references)
        authored, pictures = assigned_sources(characters, pictures), {}
    elif pictures and not any(line.strip() and not line.lstrip().startswith("#") for line in references.splitlines()):
        raise ValueError("Implicit images require character canon with Picture assignments")
    reference_plan = plan(characters, read(args.environment), visual_style=style,
                          megapixels=args.megapixels, steps=args.steps, seed=args.seed,
                          authored=authored, pictures=pictures,
                          loras=[list(item) for item in engine.normalize_lora_list(args.lora)],
                          backend_signature=digest(engine.load_workflow(engine.INITIAL_WORKFLOW_FILE)))
    if args.preview:
        print(json.dumps(reference_plan, indent=2, ensure_ascii=False))
        return
    engine.validate_runtime_environment()
    engine.verify_global_loras(args.lora)
    manifest = execute(reference_plan, args.output_dir, ComfyBackend(engine))
    print(f"G1 complete: {len(manifest['assets'])} reference assets in {args.output_dir}/manifest.json")


def independent_sources(engine, subjects, overrides):
    """Resolve explicit images not owned by a character, without inventing Subjects."""
    owned = {n for row in engine.parse_subject_registry(subjects).values() for n in row["picture_ids"]}
    result = {}
    for number, image in overrides.items():
        if number in owned:
            continue
        path, error = engine._validate_comfy_input_image(image, engine.COMFY_INPUT)
        if error:
            raise ValueError(f"Invalid Picture {number}: {error}")
        result[str(number)] = dict(image_name=image, path=path, sha256=file_digest(path))
    return result


if __name__ == "__main__":
    main()
