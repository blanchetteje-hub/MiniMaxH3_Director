"""Read-only qualification checks against durable production artifacts."""
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import subprocess

from PIL import Image
from rendering.references import digest, file_digest, read
from rendering.stitching import accepted_clips, probe
from rendering.workflows import load_assets
from qualification.spec import HERE, subject_text

PLANNING = {"story_expansion", "story_to_beats", "character_initialization", "environment_architect"}
DIRECTION = {"director_h3", "director_h3_validation"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def history(root):
    path = Path(root) / "logs" / "prompt_history.jsonl"
    return [json.loads(line)["metadata"] for line in path.read_text(encoding="utf-8").splitlines()]


def audit_run(root, case, *, decode=True):
    root = Path(root).resolve()
    count, duration = case["count"], case["duration"]
    identity = read(root / "inputs.json")
    expected = dict(story=case["story"], subjects=subject_text(case), canon="", exclusions=[],
                    instructions="", count=count, duration=duration, megapixels=case["megapixels"],
                    steps=case["steps"], seed=case["seed"], style=case["visual_style"],
                    no_music=case["no_music"], loras=[], bypass=False, existing_beats=None)
    for key, value in expected.items():
        require(identity.get(key) == value, f"Fixed input changed: {key}")
    authored = {name.casefold(): rows for name, rows in identity["authored"].items()}
    require(set(authored) == {i["name"].casefold() for i in case["images"]},
            "Unexpected authored identity mapping")
    require((root / "expanded_story.txt").read_text(encoding="utf-8").strip(),
            "Missing P1 expansion")
    beats = read(root / "beats.json")["beats"]
    require([b["beat_number"] for b in beats] == list(range(1, count + 1))
            and all(b["beat_text"].strip() for b in beats), "Beat plan is incomplete")
    cast = read(root / "characters.json")["characters"]
    require(sorted(row["name"].casefold() for row in cast) ==
            sorted(name.casefold() for name in case["cast"]), "Character canon differs from fixed cast")
    require(read(root / "environment.json")["starting_location"], "Missing P5 location")

    director = root / "director"
    checkpoint = read(director / "checkpoint.json")
    require(checkpoint["completed"] == count, "Director checkpoint is incomplete")
    manifest_path = root / "references" / "manifest.json"
    characters, locations, independent = load_assets(
        manifest_path, include_pictures=True, include_locations=True)
    beat_locations = checkpoint.get("beat_backgrounds")
    if beat_locations is None and len(locations) == 1:
        beat_locations = [next(iter(locations))] * count
    require(isinstance(beat_locations, list) and len(beat_locations) == count,
            "Missing beat background assignments")
    for image in case["images"]:
        name = image["name"].casefold()
        source = HERE / image["file"]
        rows = authored[name]
        require(len(rows) == 1 and rows[0]["sha256"] == file_digest(source)
                and file_digest(rows[0]["path"]) == rows[0]["sha256"],
                f"Authored identity source changed: {name}")
        with Image.open(source) as original, Image.open(characters[name]["path"]) as generated:
            a, b = original.convert("RGBA"), generated.convert("RGBA")
            require(a.size == b.size and a.tobytes() == b.tobytes(),
                    f"G1 did not preserve authored identity pixels: {name}")

    package = read(root / "jobs.json")
    jobs = package["jobs"]
    require(len(jobs) == count and package["director_input_sha256"] == checkpoint["input_sha256"],
            "Render package is incomplete or differs from Director checkpoint")
    used = set()
    warnings = 0
    for n, job in enumerate(jobs, 1):
        prefix = director / f"beat_{n:03d}"
        prompt = Path(str(prefix) + "_h3.txt").read_text(encoding="utf-8")
        report = read(str(prefix) + "_validation.json")
        closing = read(str(prefix) + "_state.json")
        require(report["valid"] is True and report["closing_state"] == closing,
                f"Beat {n} is not accepted")
        if n == count:
            require(closing == checkpoint["world_state"], "Final continuity checkpoint differs")
        warnings += len(report.get("warnings", []))
        require(job["source_prompt_sha256"] == hashlib.sha256(prompt.encode()).hexdigest(),
                f"Beat {n} source prompt changed")
        for key in ("duration", "steps", "megapixels"):
            require(job[key] == case[key], f"Segment {n} generation parameter changed: {key}")
        require(job["seed"] == int(digest([case["seed"], n])[:16], 16) % (2**63 - 1) + 1,
                f"Segment {n} render seed differs")
        require(job["location"] == locations.get(beat_locations[n-1].casefold()),
                f"Segment {n} location reference mismatch")
        names = set()
        for picture in job["pictures"]:
            name = picture["name"].casefold()
            asset = characters[name] if picture.get("subject_id") is not None else independent[int(picture["name"].split()[-1])]
            require(all(picture[key] == asset[key] for key in ("id", "path", "sha256", "file")),
                    f"Segment {n} character binding mismatch: {name}")
            names.add(name)
        used.update(names)
        if case.get("authored_every_beat"):
            require(set(authored).issubset(names), f"Segment {n} lost authored identity binding")
    require(set(authored).issubset(used), "Authored identity never reached a render job")

    clips = accepted_clips(package, root / "segments")
    segments = read(root / "segments" / "checkpoint.json")["results"]
    require(len({row["prompt_id"] for row in segments}) == count
            and all(row["prompt_id"] for row in segments), "Missing or duplicate ComfyUI prompt IDs")
    assembly = read(root / "final.assembly.json")
    expected_clips = [{"file": str(path), "duration": seconds, "sha256": file_digest(path)}
                      for path, seconds in clips]
    require(assembly["package_sha256"] == digest(package)
            and assembly["segments"] == expected_clips, "Final assembly segment order/hash mismatch")
    final = root / "final.mp4"
    checksum = file_digest(final)
    require(assembly["result"]["sha256"] == checksum
            and assembly["result"]["planned_duration"] == count * duration,
            "Final video differs from assembly record")
    media = probe(final)
    require(media == assembly["result"]["media"]
            and media["has_audio"] and math.isfinite(media["duration"])
            and abs(media["duration"] - count * duration) <= 0.1,
            "Final duration, audio or media metadata differs")
    if decode:
        subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-i", str(final),
                        "-map", "0:v:0", "-map", "0:a:0", "-f", "null", "-"],
                       check=True, capture_output=True)

    records = history(root)
    requests = [row for row in records if row.get("entry_type") == "request"]
    responses = [row for row in records if row.get("entry_type") == "response"]
    require(requests and all(row.get("seed") == case["llm_seed"] for row in requests),
            "LLM request seed differs from fixed fixture")
    require({row.get("purpose") for row in requests} == PLANNING | DIRECTION,
            "Unexpected or missing LLM stage types")
    for purpose in PLANNING:
        require(any(row.get("purpose") == purpose for row in responses),
                f"Missing completed LLM stage: {purpose}")
    for purpose in DIRECTION:
        require({row.get("beat") for row in responses if row.get("purpose") == purpose} ==
                set(range(1, count + 1)), f"Incomplete LLM beat coverage: {purpose}")
    return {"segments": count, "duration": media["duration"], "final_sha256": checksum,
            "media": media, "decoded": decode, "authored_identities": sorted(authored),
            "llm_requests": dict(Counter(row["purpose"] for row in requests)),
            "llm_responses": len(responses), "continuity_warnings": warnings,
            "render_collection_seconds": sum(row.get("collection_seconds", 0) for row in segments)}


def resume_snapshot(root):
    root = Path(root)
    state = read(root / "segments" / "checkpoint.json")
    require(state["results"] and state["pending"] is None, "Crash missed a safe G4 boundary")
    completed = read(root / "director" / "checkpoint.json")["completed"]
    paths = ["expanded_story.txt", "beats.json", "characters.json", "environment.json",
             "references/manifest.json"]
    for n in range(1, completed + 1):
        paths.extend(f"director/beat_{n:03d}_{suffix}"
                     for suffix in ("h3.txt", "validation.json", "state.json"))
    return {"results": state["results"], "director_completed": completed,
            "files": {name: file_digest(root / name) for name in paths},
            "history_records": len(history(root))}


def verify_resume(root, before, events):
    root = Path(root)
    after = read(root / "segments" / "checkpoint.json")["results"]
    count = len(before["results"])
    require(after[:count] == before["results"], "Previously committed render result changed")
    for name, checksum in before["files"].items():
        require(file_digest(root / name) == checksum, f"Previously accepted artifact changed: {name}")
    for row in history(root)[before["history_records"]:]:
        if row.get("entry_type") != "request":
            continue
        require(row.get("purpose") not in PLANNING, "Resume repeated a completed planning stage")
        require(row.get("beat", 0) > before["director_completed"],
                "Resume repeated an accepted Director beat")
    require(not any(e["phase"] == 2 and e["event"] == "render_start" and e["value"] <= count
                    for e in events), "Resume rendered an already committed segment")
    return {"preserved_segments": count, "preserved_director_beats": before["director_completed"]}
