"""P4: independent cast initialization, validation and source-bound checkpoint."""

import hashlib
import json
from pathlib import Path
import re
import tempfile
import os

from prompt_loader import render_prompt
from llm_json import decode, unique_object as _unique_object
from rendering.references import MAX_IMAGE_REFERENCES


PURPOSE = "character_initialization"
VERSION = 6
_CORE = ("name", "age", "gender", "clothing")
_PRESENCE = ("status", "initial_state", "reason")
_KEYS = set(_CORE + _PRESENCE + ("other_facts",))
_PLACEHOLDERS = {"unknown", "unspecified", "undetermined", "not specified", "not applicable", "n/a", "none", "tbd", "?", "unclear"}


class CharacterInitializationError(RuntimeError):
    """P4 failed; stop rather than regenerate accepted upstream artifacts."""


def picture_slots(numbers):
    """<summary>Canonicalize the numbered authored image slots.</summary>"""
    numbers = tuple(numbers)
    if any(type(n) is not int and (not isinstance(n, str) or not re.fullmatch(r"[1-9]", n))
           for n in numbers):
        raise ValueError(f"Implicit Picture slots must be distinct integers between 1 and {MAX_IMAGE_REFERENCES}")
    slots = tuple(sorted(int(n) for n in numbers))
    if len(set(slots)) != len(slots) or any(not 1 <= n <= MAX_IMAGE_REFERENCES for n in slots):
        raise ValueError(f"Implicit Picture slots must be distinct integers between 1 and {MAX_IMAGE_REFERENCES}")
    return slots


def build_messages(story, expanded_story, beats, subject_definitions="", canonical_data="", *, implicit_pictures=()):
    """Assemble the two exact messages sent by production."""
    slots = picture_slots(implicit_pictures)
    system = render_prompt(PURPOSE, "system")
    if slots:
        system += "\n\n" + render_prompt("implicit_subject_assignment", "system")
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": render_prompt(
            PURPOSE, "user",
            STORY=story, SUBJECTS=subject_definitions,
            CANONICAL_DATA=canonical_data, EXPANDED_STORY=expanded_story,
            BEATS="\n".join(f"{i}. {beat}" for i, beat in enumerate(beats, 1)),
        )},
    ]
    if slots:
        messages[1]["content"] += "\n\n" + render_prompt(
            "implicit_subject_assignment", "user", PICTURES=", ".join(f"<Picture {n}>" for n in slots))
    return messages


def _text(value, label, *, empty=False):
    if not isinstance(value, str):
        raise ValueError(f"{label} must be a string")
    value = " ".join(value.split())
    if not value and not empty:
        raise ValueError(f"{label} must not be empty")
    return value


def _specific_text(value, label, *, allow_na=False, allow_none=False):
    value = _text(value, label)
    normalized = value.casefold().strip(" .,;")
    if normalized in _PLACEHOLDERS and not (
        (allow_na and normalized == "n/a") or (allow_none and normalized == "none")
    ):
        raise ValueError(f"{label} must be a concrete value")
    return value


def parse_result(raw, authored_names=(), *, implicit_pictures=()):
    """Validate exact wire shape; return canon and opening-presence projections."""
    if isinstance(raw, str):
        raw = decode(raw, stage="P4")
    slots = picture_slots(implicit_pictures)
    if slots and authored_names:
        raise ValueError("Implicit Picture assignments cannot coexist with authored Subjects")
    required = {"characters", "image_subjects"} if slots else {"characters"}
    if not isinstance(raw, dict) or set(raw) != required or not isinstance(raw["characters"], list):
        raise ValueError(f"Expected one JSON object with keys {sorted(required)}")
    authored = {name.casefold(): name for name in authored_names}
    seen, characters, presence = set(), [], []
    fields = ["age", "clothing", "gender"]
    for row in raw["characters"]:
        if not isinstance(row, dict) or set(row) != _KEYS:
            raise ValueError(f"Character record must have exactly {sorted(_KEYS)}")
        age = row["age"]
        if type(age) is not int or age < 0:
            raise ValueError("age must be a nonnegative integer in years")
        record = {
            "name": _specific_text(row["name"], "name"),
            "age": age,
            "gender": _specific_text(row["gender"], "gender"),
            "clothing": _specific_text(row["clothing"], "clothing", allow_na=True),
        }
        name = record["name"]
        key = name.casefold()
        if key in seen:
            raise ValueError(f"Duplicate character: {name}")
        if key in authored and name != authored[key]:
            raise ValueError(f"Use exact authored name: {authored[key]}")
        seen.add(key)
        clothing = record["clothing"].strip(" ,.;")
        if not clothing or clothing.casefold() == key:
            raise ValueError(f"Unusable clothing for {name}")
        record["clothing"] = "N/A" if clothing.casefold() == "n/a" else clothing
        facts = row["other_facts"]
        if not isinstance(facts, dict) or not facts:
            raise ValueError(f"other_facts must be a nonempty object of concrete visual identity attributes for {name}")
        for raw_field, value in facts.items():
            field = re.sub(r"[^a-z0-9]+", "_", _text(raw_field, "field").casefold()).strip("_")
            if not field or not field[0].isalpha() or field in _KEYS or field in record:
                raise ValueError(f"Invalid or duplicate additional fact for {name}: {field!r}")
            record[field] = _specific_text(value, "value", allow_none=True)
            if field not in fields:
                fields.append(field)
        status = row["status"]
        initial_state = _text(row["initial_state"], "initial_state", empty=True)
        reason = _text(row["reason"], "reason", empty=True)
        if status not in ("present", "absent", "unknown"):
            raise ValueError(f"Invalid opening status for {name}")
        if (status == "present") != bool(initial_state):
            raise ValueError(f"Opening state for {name} must be populated only when present")
        characters.append(record)
        presence.append({"name": name, "status": status, "initial_state": initial_state, "reason": reason})
    if missing := set(authored) - seen:
        raise ValueError("Missing authored Subjects: " + ", ".join(authored[key] for key in sorted(missing)))
    result = {"fields": fields, "characters": characters, "opening_presence": presence}
    if slots:
        names = raw["image_subjects"]
        if not isinstance(names, list) or len(names) != len(slots):
            raise ValueError("Not enough eligible main characters for supplied images; define subjects.txt for incidental Pictures")
        if any(not isinstance(name, str) or name not in {row["name"] for row in characters} for name in names):
            raise ValueError("Implicit image Subjects must use exact canonical character names")
        if len(set(names)) != len(names):
            raise ValueError("Implicit image Subjects must be distinct characters")
        result["picture_assignments"] = dict(zip(map(str, slots), names))
    return result


def _from_checkpoint(saved, authored_names, implicit_pictures=None):
    """Revalidate the single stored artifact against the same contract."""
    required = {"version", "source_sha256", "fields", "characters", "opening_presence"}
    assignments = saved.get("picture_assignments", {})
    if not isinstance(assignments, dict):
        raise ValueError("Invalid implicit Picture assignments")
    slots = picture_slots(assignments)
    if implicit_pictures is not None and slots != picture_slots(implicit_pictures):
        raise ValueError("Character canon lacks matching implicit Picture assignments; regenerate P4 or choose matching images")
    if slots:
        required.add("picture_assignments")
        if authored_names:
            raise ValueError("Implicit Picture assignments cannot coexist with authored Subjects")
    if set(saved) != required or set(assignments) != set(map(str, slots)):
        raise ValueError("Invalid character initialization checkpoint")
    if not isinstance(saved["characters"], list) or not isinstance(saved["opening_presence"], list):
        raise ValueError("Invalid character initialization checkpoint lists")
    if len(saved["characters"]) != len(saved["opening_presence"]):
        raise ValueError("Character initialization checkpoint coverage mismatch")
    rows = []
    for record, opening in zip(saved["characters"], saved["opening_presence"]):
        if not isinstance(record, dict) or not isinstance(opening, dict) or set(opening) != {"name", *_PRESENCE}:
            raise ValueError("Invalid character initialization checkpoint record")
        if record["name"] != opening["name"]:
            raise ValueError("Character initialization checkpoint identity mismatch")
        rows.append({
            **{key: record[key] for key in _CORE},
            **{key: opening[key] for key in _PRESENCE},
            "other_facts": {key: val for key, val in record.items() if key not in _CORE},
        })
    wire = {"characters": rows}
    if slots:
        wire["image_subjects"] = [assignments[str(n)] for n in slots]
    parsed = parse_result(wire, authored_names, implicit_pictures=slots)
    if any(parsed[key] != saved[key] for key in parsed):
        raise ValueError("Character initialization checkpoint normalization mismatch")
    return saved


def validate_artifact(saved, authored_names=(), *, implicit_pictures=None):
    """Validate accepted P4 canon for explicit reuse (never invoke inference)."""
    if (not isinstance(saved, dict) or saved.get("version") != VERSION
            or not re.fullmatch(r"[0-9a-f]{64}", str(saved.get("source_sha256", "")))):
        raise ValueError("Unsupported or invalid character canon artifact")
    return _from_checkpoint(saved, authored_names, implicit_pictures)


def load_artifact(path, authored_names=(), *, implicit_pictures=None):
    return validate_artifact(
        json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=_unique_object),
        authored_names, implicit_pictures=implicit_pictures,
    )


def reference_definitions(artifact, authored_text):
    """Project the persisted implicit ownership into the existing D1/D3 contract."""
    assignments = artifact.get("picture_assignments")
    if not assignments:
        return authored_text
    if any(line.strip() and not line.lstrip().startswith("#") for line in authored_text.splitlines()):
        raise ValueError("Implicit Picture assignments cannot override explicit reference definitions")
    validate_artifact(artifact)
    cast = {record["name"]: record for record in artifact["characters"]}
    lines = []
    for n in picture_slots(assignments):
        name = assignments[str(n)]
        record = cast[name]
        facts = "; ".join(f"{key.replace('_', ' ')}: {value}" for key, value in record.items()
                          if key != "name")
        lines.append(f"<Subject {n}> is {name}, referenced in <Picture {n}>. {facts}.")
    return "\n".join(lines)


def _save(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
            temp = handle.name
            json.dump(data, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        if temp and os.path.exists(temp):
            os.unlink(temp)


def initialize(story, expanded_story, beats, subject_definitions="", canonical_data="", *,
               authored_names=(), llm_request, path, reuse_saved=True, history_metadata=None, implicit_pictures=()):
    """Execute P4 once, or reuse a validated exact-input checkpoint. Never retry."""
    try:
        authored_names = tuple(authored_names)
        slots = picture_slots(implicit_pictures)
        if slots and (authored_names or any(line.strip() and not line.lstrip().startswith("#")
                                            for line in subject_definitions.splitlines())):
            raise ValueError("Implicit Picture assignment requires no explicit Subject or Picture definitions")
        messages = build_messages(story, expanded_story, beats, subject_definitions, canonical_data,
                                  implicit_pictures=slots)
        source_hash = hashlib.sha256(json.dumps(
            {"version": VERSION, "messages": messages, "authored_names": list(authored_names)},
            ensure_ascii=False, sort_keys=True,
        ).encode("utf-8")).hexdigest()
        saved = None
        if reuse_saved:
            try:
                saved = json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=_unique_object)
            except FileNotFoundError:
                pass
        if isinstance(saved, dict) and saved.get("version") == VERSION and saved.get("source_sha256") == source_hash:
            artifact = validate_artifact(saved, authored_names, implicit_pictures=slots)
        else:
            raw = llm_request(
                messages, response_format=None, parse_json_response=False,
                single_content_attempt=True, max_retries=1, complete_prompt=True,
                history_metadata={**(history_metadata or {}), "purpose": PURPOSE},
            )
            artifact = {"version": VERSION, "source_sha256": source_hash, **parse_result(raw, authored_names, implicit_pictures=slots)}
            _save(path, artifact)
        # The existing WorldState seeding interface consumes two presence lists.
        authored = {name.casefold() for name in authored_names}
        present = [
            {key: row[key] for key in ("name", "initial_state", "reason")}
            for row in artifact["opening_presence"]
            if row["name"].casefold() not in authored and row["status"] == "present"
        ]
        registered = [
            {key: row[key] for key in ("name", "status", "initial_state")}
            for row in artifact["opening_presence"] if row["name"].casefold() in authored
        ]
        return artifact, present, registered
    except Exception as error:
        raise CharacterInitializationError(f"Character initialization failed: {error}") from error


def main():
    """Inspect or execute just P4 against existing project inputs."""
    import argparse
    import sys
    from contextlib import redirect_stdout

    with redirect_stdout(sys.stderr):
        import minimax

    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument("--story", default=minimax.STORY_FILE)
    parser.add_argument("--expanded-story", default=minimax.EXPANDED_STORY_FILE)
    parser.add_argument("--beats", default=minimax.BEATS_FILE)
    parser.add_argument("--subjects", default=minimax.SUBJECT_DEFINITIONS_FILE)
    parser.add_argument("--canonical-data", default=minimax.CANONICAL_DATA_FILE)
    parser.add_argument("--picture-slots", nargs="+", type=int, default=[], help="Implicit image slot numbers (no authored definitions)")
    parser.add_argument("--output", help="Execute once and write the accepted result here. Omit to preview messages only.")
    args = parser.parse_args()
    story, _ = minimax.parse_story_beat_instructions(minimax.load_text_file(args.story))
    expanded_story = minimax.load_text_file(args.expanded_story, required=False) or story
    subjects = minimax.load_text_file(args.subjects, required=False)
    canon = minimax.load_text_file(args.canonical_data, required=False)
    beats = minimax.load_beats(args.beats)
    if not story or not beats:
        parser.error("An authored story and accepted beats are required.")
    if args.output is None:
        print(json.dumps(build_messages(story, expanded_story, beats, subjects, canon, implicit_pictures=args.picture_slots), indent=2, ensure_ascii=False))
        return
    with redirect_stdout(sys.stderr):
        result, _, _ = initialize(
            story, expanded_story, beats, subjects, canon,
            authored_names=[row["name"] for row in minimax.parse_subject_registry(subjects).values()],
            llm_request=minimax.ask_llm, path=args.output, reuse_saved=False, implicit_pictures=args.picture_slots,
        )
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
