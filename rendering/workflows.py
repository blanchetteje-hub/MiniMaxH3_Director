"""G2: assemble render jobs and bind accepted H3 prompts to G1 assets.

Planning never submits a GPU job. Append graphs are materialized only after
the predecessor video exists; the existing native Guide builder owns timing.
"""
import argparse
import hashlib
import math
from pathlib import Path
import re

from rendering.references import MAX_IMAGE_REFERENCES, digest, file_digest, read, save

PICTURE = re.compile(r"<Picture\s+(\d+)>", re.I)
VIDEO = re.compile(r"<Video\s+(\d+)>", re.I)
SECTION = re.compile(r"(?m)^(subject_definitions|retention_analysis|detailed_description|overall_soundscape|non_diegetic_music):[ \t]*")
TIME = re.compile(r"(?m)^At (\d+):(\d{2})\.(\d{3}) seconds,")


def split_prompt(prompt):
    matches = list(SECTION.finditer(prompt))
    expected = ["subject_definitions", "retention_analysis", "detailed_description",
                "overall_soundscape", "non_diegetic_music"]
    if [m[1] for m in matches] != expected or prompt[:matches[0].start()].strip():
        raise ValueError("Expected the five accepted H3 sections in order")
    return {m[1]: prompt[m.end():matches[i+1].start() if i+1 < len(matches) else len(prompt)].strip()
            for i, m in enumerate(matches)}


def load_assets(manifest_path, *, include_pictures=False, include_locations=False):
    """<summary>Verify G1 assets and optionally return a mapping of all location orbits.</summary>"""
    path = Path(manifest_path).resolve()
    manifest = read(path)
    plan = manifest["plan"]
    if manifest.get("version") != 1 or plan.get("version") != 1:
        raise ValueError("Unsupported G1 manifest")
    if digest(plan) != manifest["plan_sha256"]:
        raise ValueError("G1 plan hash mismatch")
    jobs = plan["jobs"]
    ids = {j["id"] for j in jobs}
    if len(ids) != len(jobs) or ids != set(manifest["assets"]):
        raise ValueError("G1 manifest is incomplete or contains unexpected assets")
    characters = {}
    pictures = {}
    locations = {}
    for job in jobs:
        asset = manifest["assets"][job["id"]]
        if (digest({k: v for k, v in job.items() if k != "id"}) != job["id"]
                or asset["name"] != job["name"] or asset["kind"] != job["kind"]):
            raise ValueError("G1 asset identity mismatch")
        filename = asset["file"]
        suffix = ".mp4" if job["kind"] == "location" else ".png"
        if filename != job["id"] + suffix:
            raise ValueError("Unexpected G1 asset filename")
        media = path.parent / filename
        if not media.is_file() or file_digest(media) != asset["sha256"]:
            raise ValueError(f"G1 asset changed or missing: {media}")
        record = {**asset, "id": job["id"], "path": str(media)}
        if job["kind"] == "location":
            key = job["name"].casefold()
            if key in locations:
                raise ValueError(f"Duplicate location asset: {job['name']}")
            locations[key] = record
        elif job["kind"] == "character":
            key = job["name"].casefold()
            if key in characters:
                raise ValueError("Duplicate character asset")
            characters[key] = record
        elif job["kind"] == "picture":
            number = int(job["name"].split()[-1])
            if number in pictures:
                raise ValueError("Duplicate independent Picture")
            pictures[number] = record
        else:
            raise ValueError("Unsupported reference kind")
    if not locations:
        raise ValueError("Missing location reference")
    if not include_locations and len(locations) != 1:
        raise ValueError("Multiple locations require a location mapping")
    location = locations if include_locations else next(iter(locations.values()))
    return (characters, location, pictures) if include_pictures else (characters, location)


def bind(prompt, characters, parse_registry, *, pictures=None):
    """<summary>Bind up to nine images while preserving text for every subject.</summary>"""
    sections = split_prompt(prompt)
    definitions = sections["subject_definitions"]
    registry = parse_registry(definitions)
    if VIDEO.search(prompt):
        raise ValueError("Accepted prompt already uses Video tags; explicit binding required")
    pictures = pictures or {}
    # Reserve authored inputs first, then spend the remaining slots in subject order.
    ordered = sorted(registry, key=lambda sid: not registry[sid].get("picture_ids"))
    selected = set(ordered[:max(0, MAX_IMAGE_REFERENCES - len(pictures))])
    names = set()
    replacements = {}
    bindings = []
    for sid, record in registry.items():
        name = record["name"]
        key = name.casefold()
        if key not in characters:
            raise ValueError(f"No G1 character asset for {name}")
        if key in names:
            raise ValueError(f"Duplicate character binding: {name}")
        names.add(key)
        replacement = name
        if sid in selected:
            slot = len(bindings) + 1
            bindings.append({"picture_number": slot, "subject_id": sid, **characters[key]})
            replacement = f"<Picture {slot}>"
        for old in record.get("picture_ids", []):
            if old in replacements:
                raise ValueError(f"Ambiguous authored Picture {old}")
            replacements[old] = replacement
    for old, asset in sorted(pictures.items()):
        if old in replacements:
            raise ValueError(f"Ambiguous independent Picture {old}")
        if len(bindings) < MAX_IMAGE_REFERENCES:
            slot = len(bindings) + 1
            replacements[old] = f"<Picture {slot}>"
            bindings.append({"picture_number": slot, "subject_id": None, **asset})
        else:
            replacements[old] = "the described visual reference"
    used = {int(m[1]) for m in PICTURE.finditer(prompt)}
    if used - set(replacements):
        raise ValueError(f"Unbound authored Picture tags: {sorted(used - set(replacements))}")
    remapped = PICTURE.sub(lambda m: replacements[int(m[1])], prompt)
    # Append bindings to the definitions section, not the timed action text.
    # Subject IDs remain unchanged. Existing authored Picture tags now point
    # to G1's identity-conditioned, canon-clothed reference of the same person.
    new_sections = split_prompt(remapped)
    lines = [] if new_sections["subject_definitions"] == "N/A" else [new_sections["subject_definitions"]]
    for binding in bindings:
        if binding["subject_id"] is None:
            lines.append(f"<Picture {binding['picture_number']}> is an independent authored visual reference.")
            continue
        lines.append(f"<Picture {binding['picture_number']}> defines the identity, physical appearance and clothing of <Subject {binding['subject_id']}> ({binding['name']}).")
    lines.append("<Video 1> defines the static location layout and architecture, not characters, current action or camera framing.")
    start = SECTION.search(remapped)
    second = list(SECTION.finditer(remapped))[1]
    result = remapped[:start.end()] + "\n" + "\n".join(lines) + "\n\n" + remapped[second.start():]
    return result, bindings


def plan_jobs(director_dir, manifest_path, *, duration, megapixels, steps, seed,
              loras, parse_registry, expected_count, workflow_signatures, accepted_count=None):
    """<summary>Bind each accepted beat to its saved location orbit and render mode.</summary>"""
    if type(duration) not in (float, int) or not math.isfinite(duration) or duration <= 0:
        raise ValueError("Duration must be positive")
    if type(megapixels) not in (float, int) or not math.isfinite(megapixels) or megapixels <= 0:
        raise ValueError("Resolution must be positive")
    if type(steps) is not int or steps <= 0 or type(seed) is not int or not 0 <= seed < 2**63:
        raise ValueError("Invalid steps or seed")
    root = Path(director_dir)
    checkpoint = read(root / "checkpoint.json")
    completed = checkpoint["completed"]
    count = expected_count if accepted_count is None else accepted_count
    if type(completed) is not int or type(count) is not int or not 0 < count <= completed <= expected_count or (accepted_count is None and completed != expected_count):
        raise ValueError("Requested Director prefix is not accepted")
    characters, locations, pictures = load_assets(
        manifest_path, include_pictures=True, include_locations=True)
    assignments = checkpoint.get("beat_backgrounds")
    if assignments is None and len(locations) == 1:
        assignments = [next(iter(locations))] * expected_count
    if (not isinstance(assignments, list) or len(assignments) != expected_count
            or any(not isinstance(name, str) or name.casefold() not in locations for name in assignments)):
        raise ValueError("Director checkpoint must assign a saved location to every beat")
    jobs = []
    for number in range(1, count + 1):
        prefix = root / f"beat_{number:03d}"
        prompt = Path(str(prefix) + "_h3.txt").read_text(encoding="utf-8")
        report = read(str(prefix) + "_validation.json")
        closing = read(str(prefix) + "_state.json")
        if report.get("valid") is not True or report.get("closing_state") != closing:
            raise ValueError(f"Beat {number} acceptance/state mismatch")
        if number == completed and closing != checkpoint["world_state"]:
            raise ValueError("Final Director checkpoint mismatch")
        times = TIME.findall(split_prompt(prompt)["detailed_description"])
        if not times or sum(int(x)*m for x,m in zip(times[-1], (60000,1000,1))) != round(duration*1000):
            raise ValueError(f"Beat {number} duration does not match accepted prompt")
        bound, bindings = bind(prompt, characters, parse_registry, pictures=pictures)
        location = locations[assignments[number-1].casefold()]
        mode = "append" if jobs and jobs[-1]["location"]["id"] == location["id"] else "initial"
        job = dict(segment=number, conditioning_mode=mode, duration=duration,
                   megapixels=megapixels, steps=steps, loras=loras,
                   seed=int(digest([seed, number])[:16],16) % (2**63-1)+1,
                   source_prompt_sha256=hashlib.sha256(prompt.encode()).hexdigest(),
                   h3_prompt=bound, pictures=bindings, location=location,
                   predecessor=jobs[-1]["id"] if mode == "append" else None,
                   workflow_sha256=workflow_signatures[mode])
        jobs.append({"id": digest(job), **job})
    return {"version": 1, "director_input_sha256": checkpoint["input_sha256"], "jobs": jobs}


def verify_asset(asset):
    path = Path(asset["path"])
    if not path.is_file() or file_digest(path) != asset["sha256"]:
        raise ValueError(f"Render asset changed or missing: {path}")


def materialize(job, engine, *, previous_video=None):
    """Build the actual graph, without submission. No timestamp conversion."""
    if digest({k:v for k,v in job.items() if k != "id"}) != job["id"]:
        raise ValueError("Render job hash mismatch")
    mode = job["conditioning_mode"]
    if mode not in ("initial", "append"):
        raise ValueError("Unsupported conditioning mode")
    template = engine.INITIAL_WORKFLOW_FILE if mode == "initial" else engine.APPEND_WORKFLOW_FILE
    # Template overrides are not authoritative in G2; all reference slots come from G1.
    if digest(engine.load_workflow(template)) != job["workflow_sha256"]:
        raise ValueError("Workflow template changed since G2 planning")
    verify_asset(job["location"])
    refs = {}
    for asset in job["pictures"]:
        verify_asset(asset)
        refs[str(asset["picture_number"])] = dict(name=asset["name"], picture_number=asset["picture_number"],
                                   image_name=asset["file"], image_path=asset["path"])
    kwargs = dict(steps=job["steps"], loras=job["loras"], noise_seed=job["seed"],
                  output_prefix=f"video/g2_{job['id'][:16]}/segment_{job['segment']:04d}",
                  location_reference_video_path=job["location"]["path"],
                  character_reference_images=refs,
                  excluded_picture_ids=list(range(1, MAX_IMAGE_REFERENCES + 1)))
    if mode == "initial":
        if previous_video is not None:
            raise ValueError("Initial job cannot consume a predecessor")
        graph = engine.prepare_initial_workflow(job["duration"], job["megapixels"],
                                                job["h3_prompt"], job["segment"], **kwargs)
    else:
        if not previous_video:
            raise ValueError("Append graph requires the actual completed predecessor video")
        graph = engine.prepare_append_workflow(job["duration"], job["h3_prompt"],
                                               previous_video, job["segment"], megapixels=job["megapixels"], **kwargs)
    _, quality = engine.find_workflow_node(graph, engine.QUALITY_NODE_NAME, "G2 graph", "FloatConstant")
    if quality["inputs"]["value"] != job["megapixels"]:
        raise ValueError("Workflow Quality differs from RenderJob megapixels")
    _, node = engine.find_workflow_node(graph, engine.PROMPT_NODE_NAME, "G2 graph", "DPRandomGenerator")
    if node["inputs"]["text"] != job["h3_prompt"]:
        raise ValueError("Workflow builder unexpectedly modified the accepted bound prompt")
    return graph


def main():
    import minimax as engine
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--director-dir", default="data/director_sequence_v1")
    parser.add_argument("--manifest", default="data/render_references/manifest.json")
    parser.add_argument("--output-dir", default="data/render_jobs")
    parser.add_argument("--beats", default=engine.BEATS_FILE)
    parser.add_argument("--duration", type=float, required=True)
    parser.add_argument("--megapixels", type=float, default=engine.DEFAULT_GENERATED_PROMPT_MEGAPIXELS)
    parser.add_argument("--steps", type=int, default=engine.DEFAULT_GENERATED_PROMPT_STEPS)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--lora", action="append", type=engine.parse_lora_spec, default=[])
    parser.add_argument("--preview", action="store_true", help="Plan only; do not write jobs or stage images")
    args = parser.parse_args()
    engine.configure_reference_image_overrides(args)
    signatures = {mode: digest(engine.load_workflow(path)) for mode,path in
                  (("initial",engine.INITIAL_WORKFLOW_FILE),("append",engine.APPEND_WORKFLOW_FILE))}
    package = plan_jobs(args.director_dir, args.manifest, duration=args.duration,
                        megapixels=args.megapixels, steps=args.steps, seed=args.seed,
                        loras=[list(x) for x in engine.normalize_lora_list(args.lora)],
                        parse_registry=engine.parse_subject_registry,
                        expected_count=len(engine.load_beats(args.beats)), workflow_signatures=signatures)
    for job in package["jobs"]:
        print(f"Segment {job['segment']}: {job['conditioning_mode']}; " +
              ", ".join(f"Picture {p['picture_number']} = {p['name']}" for p in job["pictures"]) +
              "; Video 1 = location")
    if args.preview:
        return
    output = Path(args.output_dir)
    path = output / "jobs.json"
    if path.exists() and read(path) != package:
        raise ValueError("Render jobs changed; choose a new output directory")
    engine.verify_global_loras(args.lora)
    graph = materialize(package["jobs"][0], engine)
    save(output / "segment_001_workflow.json", graph)
    save(path, package)
    print(f"G2 complete: {len(package['jobs'])} render jobs in {path}; first graph ready. No jobs submitted.")


if __name__ == "__main__":
    main()
