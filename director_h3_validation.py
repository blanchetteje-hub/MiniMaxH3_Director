"""D3: validate a saved H3 prompt without rerunning the Director or committing state."""
import json
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
import re

from narrative_planning import _atomic_text, _unique_object
from prompt_loader import render_prompt
from world_state import (
    UNKNOWN, ACTION_CONTRACT, build_state_action_only_contract, new_world_state,
    parse_and_dry_run_state_actions, seed_canonical_static_location_state,
    seed_current_segment_subject_identities, validate_world_state,
)

PURPOSE = "director_h3_validation"
ISSUE_TYPES = {
    "beat_execution", "opening_state_conflict", "identity_presence",
    "physical_continuity", "unauthorized_change", "unsupported_state_change",
}


def _calibration_location(location):
    """Recognize unambiguous physical support nouns in canonical fixture names."""
    location = deepcopy(location)
    for entry in location.get("anchors", []) + location.get("objects", []):
        if entry.get("world_state_role") != "fixture":
            continue
        if re.search(r"\b(?:shelf|shelves|counter|countertop|table|ledge|rack|workbench)\s*$",
                     entry.get("name", ""), re.I):
            entry["world_state_role"] = "fixture_support"
    return location


def _calibration_wardrobe(clothing):
    """Project explicit comma-separated P4 garment descriptions without inventing attire."""
    if not isinstance(clothing, str) or not clothing.strip():
        return {}
    if clothing.strip().casefold() == "n/a":
        return {}
    slots = {}
    patterns = (
        ("footwear", r"\b(?:boots?|shoes?|sandals?|slippers?|footwear)\b"),
        ("lower", r"\b(?:trousers|pants|jeans|skirts?|shorts|leggings|breeches)\b"),
        ("upper", r"\b(?:tunics?|shirts?|blouses?|chemises?|bodices?|coats?|jackets?|dresses|dress|overdress|robes?|sweaters?|aprons?|vests?|wraps?|cloaks?)\b"),
    )
    for part in clothing.split(","):
        garment = part.strip()
        if not garment:
            continue
        slot = next((slot for slot, pattern in patterns if re.search(pattern, garment, re.I)), "other")
        condition = "unrolled sleeves" if re.search(r"\blong[- ]sleeved\b", garment, re.I) else UNKNOWN
        slots.setdefault(slot, []).append({"garment": garment, "condition": condition})
    return slots


def seed_calibration_state(characters, environment):
    """Seed the isolated Beat 1 test from explicit P4/P5 facts only."""
    state = new_world_state({"source_sha256": characters.get("source_sha256")})
    state = seed_current_segment_subject_identities(
        state, [{"name": row["name"], "gender": row["gender"]}
                for row in characters["characters"]], identity_authority="character_canon")
    state, location_id = seed_canonical_static_location_state(
        state, _calibration_location(environment["location_state"]), location_name=environment["starting_location"])
    subjects = {subject["name"]: subject for subject in state["subjects"].values()}
    for row in characters["characters"]:
        subject = subjects[row["name"]]
        for slot, layers in _calibration_wardrobe(row.get("clothing")).items():
            subject["wardrobe"][slot] = layers
            subject["provenance"][f"wardrobe.{slot}"] = {"authority": "character_canon"}
    seen = set()
    for row in characters["opening_presence"]:
        name, status = row["name"], row["status"]
        if name not in subjects or name in seen or status not in {"present", "absent", UNKNOWN}:
            raise ValueError(f"Invalid opening presence: {row!r}")
        seen.add(name)
        subject = subjects[name]
        subject["presence"] = status
        subject["location_id"] = location_id if status == "present" else UNKNOWN
        # Preserve exact P4 opening prose without inferring support or posture.
        subject["provenance"]["presence"] = {
            "authority": "character_initialization", "initial_state": row["initial_state"],
        }
    if seen != set(subjects):
        raise ValueError("Opening presence must cover the canonical cast")
    validate_world_state(state)
    return state


def _compact_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _opening_facts(state, *, beat_number):
    """Name-based projection of committed facts, not a second copy of internal IDs."""
    def name(category, identifier):
        return state[category].get(identifier, {}).get("name", identifier)

    def known(mapping):
        return {key: value for key, value in mapping.items()
                if value != UNKNOWN and value != {}}

    subjects = []
    for subject in state["subjects"].values():
        row = known({
            "name": subject["name"], "presence": subject["presence"],
            "location": name("locations", subject["location_id"]),
            "support": name("props", subject["support_id"]),
            "posture": subject["posture"], "wardrobe": known(subject["wardrobe"]),
            "condition": subject["persistent_condition"], "status": subject["status"],
        })
        if beat_number == 1:
            initial = subject.get("provenance", {}).get("presence", {}).get("initial_state")
            if initial and initial != UNKNOWN:
                row["initial_state"] = initial
        subjects.append(row)
    props = []
    for prop in state["props"].values():
        placement = prop["placement"]
        if placement["kind"] == "held":
            position = {"held_by": name("subjects", placement["subject_id"])}
        elif placement["kind"] == "located":
            position = {"location": name("locations", placement["location_id"])}
            if placement.get("support_id"):
                position["support"] = name("props", placement["support_id"])
        else:
            position = {}
        props.append(known({
            "name": prop["name"], "kind": prop["kind"], "mobility": prop["mobility"],
            "status": prop["status"], **position, "contents": prop["contents"],
            "capabilities": known(prop["capabilities"]),
            "mechanism_state": prop["mechanism_state"], "condition": prop["condition"],
        }))
    return "\n".join([
        "Locations: " + _compact_json([r["name"] for r in state["locations"].values()]),
        "Subjects (one per line):", *map(_compact_json, subjects),
        "Registered props (one per line):", *map(_compact_json, props),
    ])


def _compact_actions(contract):
    """Show operation shapes derived from Python; names already appear in opening facts."""
    lines = []
    for shape in contract["prompt_operation_shapes"]:
        op = shape["op"]
        fields = ACTION_CONTRACT[op]["fields"]
        required = ACTION_CONTRACT[op]["required"]
        parts = []
        for key, value in shape.items():
            if key in ("action_id", "op"):
                continue
            field = fields[key]
            ref = field.get("ref")
            if ref:
                value = ref + " name" + (" or null" if field.get("nullable") else "")
            elif "enum" in field:
                value = "|".join(field["enum"])
            else:
                value = "text or null" if "null" in field.get("type", []) else "text"
            parts.append(f"{key}{'' if key in required else '?'}: {value}")
        lines.append(op + "(" + ", ".join(parts) + ")")
    return "\n".join(lines)


def build_messages(beat, next_beat, characters, references, opening_state, environment,
                   candidate, *, beat_number=1):
    if not beat.strip() or not candidate.strip():
        raise ValueError("A beat and saved H3 prompt are required")
    contract = build_state_action_only_contract(opening_state)
    messages = [
        {"role": "system", "content": render_prompt(PURPOSE, "system")},
        {"role": "user", "content": render_prompt(
            PURPOSE, "user", BEAT_NUMBER=str(beat_number), BEAT=beat,
            NEXT_BEAT=next_beat or "None.",
            CHARACTERS_AND_REFERENCES="\n".join([*map(_compact_json, characters), references]),
            OPENING_STATE=_opening_facts(opening_state, beat_number=beat_number),
            ENVIRONMENT=environment, ACTION_CONTRACT=_compact_actions(contract),
            CANDIDATE=candidate)},
    ]
    return messages, contract


def parse_result(raw):
    if isinstance(raw, str):
        raw = json.loads(raw, object_pairs_hook=_unique_object)
    if not isinstance(raw, dict) or set(raw) != {"valid", "issues", "state_actions"}:
        raise ValueError("Expected exactly valid, issues and state_actions")
    valid, issues, actions = raw["valid"], raw["issues"], raw["state_actions"]
    if type(valid) is not bool or not isinstance(issues, list) or not isinstance(actions, list):
        raise ValueError("Invalid D3 result types")
    if valid != (not issues) or (not valid and actions):
        raise ValueError("A rejected scene needs issues and no actions; an accepted scene needs no issues")
    for issue in issues:
        if (not isinstance(issue, dict) or set(issue) != {"type", "evidence", "correction"}
                or any(not isinstance(v, str) or not v.strip() for v in issue.values())
                or issue["type"] not in ISSUE_TYPES):
            raise ValueError(f"Invalid D3 issue: {issue!r}")
    return raw


def validate(beat, next_beat, characters, references, opening_state, environment,
             candidate, *, llm_request, beat_number=1):
    messages, contract = build_messages(beat, next_beat, characters, references, opening_state,
                                        environment, candidate, beat_number=beat_number)
    detail = re.search(r"(?ms)^detailed_description:\s*\n(.*?)^overall_soundscape:", candidate)
    if not detail:
        raise ValueError("Saved H3 prompt must contain detailed_description and overall_soundscape")
    raw = llm_request(messages, response_format=None, parse_json_response=False,
                      single_content_attempt=True, max_retries=1, complete_prompt=True,
                      history_metadata={"purpose": PURPOSE, "beat": beat_number})
    report = parse_result(raw)
    if not report["valid"]:
        return {**report, "dry_run": None}
    try:
        dry_run = parse_and_dry_run_state_actions(
            opening_state, {"state_actions": report["state_actions"]},
            segment_number=beat_number, name_resolution=contract["name_resolution"],
            raw_scene=detail[1].strip())
    except ValueError as error:
        return {**report, "dry_run": {"accepted": False, "error": str(error)}}
    return {**report, "dry_run": {
        "accepted": dry_run["accepted"] and not dry_run["omitted_support_actions"],
        "resolved_actions": dry_run["state_actions"],
        "outcomes": [asdict(outcome) for outcome in dry_run["outcomes"]],
        "omitted_support_actions": dry_run["omitted_support_actions"],
    }}


def main():
    import argparse
    import sys
    from contextlib import redirect_stdout
    with redirect_stdout(sys.stderr):
        import minimax
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--beat", type=int, default=1)
    parser.add_argument("--prompt", required=True, help="Saved D1 H3 prompt")
    parser.add_argument("--beats", default=minimax.BEATS_FILE)
    parser.add_argument("--characters", default=minimax.CHARACTER_CANON_FILE)
    parser.add_argument("--environment", default=minimax.ENVIRONMENT_CANON_FILE)
    parser.add_argument("--subjects", default=minimax.SUBJECT_DEFINITIONS_FILE)
    parser.add_argument("--references", help="Additional reference bindings used in D1")
    parser.add_argument("--opening-state", help="Committed WorldState JSON; required for later beats")
    parser.add_argument("--output", help="Optional JSON validation report; never writes WorldState")
    parser.add_argument("--preview", action="store_true", help="Print the request without inference")
    args = parser.parse_args()
    beats = minimax.load_beats(args.beats)
    if not 1 <= args.beat <= len(beats):
        parser.error("Beat number is out of range")
    if args.beat > 1 and not args.opening_state:
        parser.error("Later beats require --opening-state")
    read_json = lambda path: json.loads(Path(path).read_text(encoding="utf-8"))
    characters, env = read_json(args.characters), read_json(args.environment)
    state = read_json(args.opening_state) if args.opening_state else seed_calibration_state(characters, env)
    refs = minimax.load_text_file(args.subjects, required=False)
    if args.references:
        refs += "\n" + Path(args.references).read_text(encoding="utf-8")
    candidate = Path(args.prompt).read_text(encoding="utf-8")
    inputs = (beats[args.beat - 1], beats[args.beat] if args.beat < len(beats) else "",
              characters["characters"], refs, state, env["setting_description"], candidate)
    if args.preview:
        messages, _ = build_messages(*inputs, beat_number=args.beat)
        print(json.dumps(messages, indent=2, ensure_ascii=False))
        return 0
    try:
        with redirect_stdout(sys.stderr):
            report = validate(*inputs, llm_request=minimax.ask_llm, beat_number=args.beat)
    except ValueError as error:
        # A malformed response is not a negative semantic verdict. Do not retry,
        # reinterpret prose, or fabricate state actions. The raw reply is logged.
        report = {"valid": None, "issues": [], "state_actions": [], "dry_run": None,
                  "error": f"D3 response or input rejected: {error}"}
    output = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    if args.output:
        _atomic_text(args.output, output)
    print(output, end="")
    return 0 if report["valid"] and report["dry_run"]["accepted"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
