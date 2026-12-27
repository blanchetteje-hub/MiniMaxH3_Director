"""P5: one environment map, one inference, deterministic reference description."""
import hashlib
import json
import re
from pathlib import Path

from narrative_planning import PlanningError, _atomic_text
from llm_json import decode, unique_object as _unique_object
from prompt_loader import render_prompt

PURPOSE = "environment_architect"
VERSION = 6
_KINDS = {
    "fixture": ("anchors", "fixture", "fixed"),
    "fixed_support": ("anchors", "fixture_support", "fixed"),
    "movable_support": ("objects", "support", "movable"),
    "detail": ("objects", "untracked", "fixed"),
}
_KIND_FROM_STATE = {v: k for k, v in _KINDS.items()}
_LOCATION_KEYS = {"name", "appearance", "dimensions", "circulation"}
_ITEM_KEYS = {"name", "description", "kind"}
_PLACEHOLDERS = {"unknown", "n/a", "none", "unspecified", "null", "tbd"}


class EnvironmentInitializationError(PlanningError):
    """Stop before direction: preserve accepted upstream planning artifacts."""


def build_messages(story, expanded_story, beats, subject_definitions="", canonical_data="", *,
                   visual_style="", include_backgrounds=True):
    """<summary>Request the opening map and the named background for each beat.</summary>"""
    system = render_prompt(PURPOSE, "system")
    if include_backgrounds:
        system = system.replace("Do not add other fields.", "Add only the background fields specified below.")
        system += (
            "\nAlso return two required fields in the same JSON object. "
            '"backgrounds" is an array of strings, each in the form "Background name | Description". '
            "Include every distinct location where an accepted beat occurs, starting with the opening location. "
            "Use one unique name per physical location and reuse that name when the story returns. "
            "Each description is a complete empty-set snapshot for a 360-degree orbit: "
            "architecture, dimensions, materials, lighting, landmarks, and routes, without characters or action. "
            'The opening background name must match the top-level "name". '
            '"beat_backgrounds" is an array containing exactly one background name per accepted beat, in order. '
            "Assign the location where the beat is staged, not a location merely mentioned in dialogue."
        )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": render_prompt(
            PURPOSE, "user", STORY=story, SUBJECTS=subject_definitions,
            CANONICAL_DATA=canonical_data, EXPANDED_STORY=expanded_story,
            BEATS="\n".join(f"{i}. {beat}" for i, beat in enumerate(beats, 1)),
            VISUAL_STYLE=visual_style,
        )},
    ]


def _text(value, label):
    if not isinstance(value, str):
        raise ValueError(f"{label} must be a string")
    value = " ".join(value.split()).strip()
    if not value or value.casefold().strip(" .") in _PLACEHOLDERS:
        raise ValueError(f"{label} must be concrete and nonempty")
    return value


def describe_location(state):
    """H3 and the Director receive the same human-readable spatial facts."""
    loc = state["location"]
    lines = [f"{loc['name']}: {loc['appearance'].rstrip('.')}. Dimensions: {loc['dimensions'].rstrip('.')}."]
    for label, entries in (("Fixed landmarks", state["anchors"]), ("Persistent objects", state["objects"])):
        if entries:
            lines.append(label + ":")
            for item in entries:
                lines.append(f"- {item['name']}: {item['description'].rstrip('.')}.")
    lines.append("Access and walking routes: " + loc["circulation"].rstrip(".") + ".")
    return "\n".join(lines)


def _saved_to_wire(raw):
    """Round-trip the canonical artifact through the same small input contract."""
    if not isinstance(raw, dict) or set(raw) != {"overall_location", "location_state"}:
        raise ValueError("Invalid environment checkpoint")
    state = raw["location_state"]
    if not isinstance(state, dict) or set(state) != {"location", "anchors", "objects"}:
        raise ValueError("Invalid canonical location state")
    loc = state["location"]
    if not isinstance(loc, dict) or set(loc) != _LOCATION_KEYS:
        raise ValueError("Invalid canonical location")
    items = []
    for group in ("anchors", "objects"):
        if not isinstance(state[group], list):
            raise ValueError(f"{group} must be an array")
        for item in state[group]:
            if not isinstance(item, dict):
                raise ValueError("Invalid canonical item")
            row = dict(item)
            key = (group, row.pop("world_state_role", None), row.pop("mobility", None))
            if key not in _KIND_FROM_STATE:
                raise ValueError("Invalid canonical item classification")
            row["kind"] = _KIND_FROM_STATE[key]
            items.append(row)
    return {"overall_location": raw["overall_location"], **loc, "items": items}


def parse_result(raw, *, saved=False, expected_count=None):
    """Validate the compact relative map, not speculative three-dimensional geometry."""
    if isinstance(raw, str):
        raw = json.loads(raw, object_pairs_hook=_unique_object) if saved else decode(raw, stage="P5")
    required = _LOCATION_KEYS | {"overall_location", "items"}
    background_keys = {"backgrounds", "beat_backgrounds"}
    if saved:
        saved_keys = {"overall_location", "location_state"}
        if not isinstance(raw, dict) or set(raw) not in (saved_keys, saved_keys | background_keys):
            raise ValueError("Invalid environment checkpoint")
        raw = {**_saved_to_wire({key: raw[key] for key in ("overall_location", "location_state")}),
               **{key: raw[key] for key in ("backgrounds", "beat_backgrounds") if key in raw}}
    if isinstance(raw, dict) and set(raw) == required | background_keys:
        raw = dict(raw)
        backgrounds = parse_backgrounds(raw.pop("backgrounds"), raw.pop("beat_backgrounds"),
                                        _text(raw["name"], "location.name"), expected_count)
    else:
        backgrounds = {}
    if not isinstance(raw, dict) or set(raw) != required:
        raise ValueError(f"Expected exactly {sorted(required)}")
    overall = _text(raw["overall_location"], "overall_location")
    loc = {key: _text(raw[key], f"location.{key}") for key in ("name", "appearance", "dimensions", "circulation")}
    result = {"location": loc, "anchors": [], "objects": []}
    if not isinstance(raw["items"], list):
        raise ValueError("items must be an array")
    names = set()
    for item in raw["items"]:
        if not isinstance(item, dict) or set(item) != _ITEM_KEYS:
            raise ValueError(f"Item requires {sorted(_ITEM_KEYS)}")
        row = {key: _text(item[key], f"item.{key}") for key in ("name", "description")}
        name_key = row["name"].casefold()
        if name_key in names:
            raise ValueError(f"Duplicate mapped item: {row['name']}")
        names.add(name_key)
        kind = item["kind"]
        if not isinstance(kind, str) or kind not in _KINDS:
            raise ValueError(f"Invalid kind for {row['name']}: {kind}")
        group, role, mobility = _KINDS[kind]
        row.update(world_state_role=role, mobility=mobility)
        result[group].append(row)
    return {
        "overall_location": overall,
        "starting_location": result["location"]["name"],
        "location_state": result,
        "setting_description": describe_location(result),
        **backgrounds,
    }


def parse_backgrounds(lines, assignments, opening, expected_count=None):
    """<summary>Validate distinct pipe-delimited locations and their ordered beat assignments.</summary>"""
    if not isinstance(lines, list) or not lines or not isinstance(assignments, list) or not assignments:
        raise ValueError("Backgrounds and beat_backgrounds must be nonempty arrays")
    names = {}
    normalized = []
    for line in lines:
        if not isinstance(line, str) or line.count("|") != 1:
            raise ValueError("Each background must use 'name | description'")
        name, description = (_text(part, "background") for part in line.split("|"))
        if name.casefold() in names:
            raise ValueError(f"Duplicate background name: {name}")
        names[name.casefold()] = name
        normalized.append(f"{name} | {description}")
    assigned = []
    for name in assignments:
        key = _text(name, "beat background").casefold()
        if key not in names:
            raise ValueError(f"Unknown beat background: {name}")
        assigned.append(names[key])
    if expected_count is not None and len(assigned) != expected_count:
        raise ValueError(f"Expected one background for each of {expected_count} beats")
    if (next(iter(names.values())) != opening or assigned[0] != opening
            or set(assigned) != set(names.values())):
        raise ValueError("Backgrounds must start with the opening location and each must be assigned")
    return {"backgrounds": normalized, "beat_backgrounds": assigned}


def validate_artifact(saved):
    """Validate accepted P5 canon for explicit reuse (never invoke inference)."""
    if (not isinstance(saved, dict) or saved.get("version") != VERSION
            or not re.fullmatch(r"[0-9a-f]{64}", str(saved.get("source_sha256", "")))):
        raise ValueError("Unsupported or invalid environment canon artifact")
    result = parse_result({key: saved[key] for key in
                           ("overall_location", "location_state", "backgrounds", "beat_backgrounds")
                           if key in saved}, saved=True)
    if saved != {"version": VERSION, "source_sha256": saved["source_sha256"], **result}:
        raise ValueError("Environment checkpoint does not match its canonical map")
    return saved


def load_artifact(path):
    return validate_artifact(
        json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=_unique_object)
    )


def project_artifact(saved):
    """D1/G1 consume the canonical map without checkpoint metadata."""
    return {key: value for key, value in validate_artifact(saved).items()
            if key not in ("version", "source_sha256")}


def initialize(story, expanded_story, beats, subject_definitions="", canonical_data="", *,
               visual_style="", llm_request, path=None, reuse_saved=True, history_metadata=None):
    """Run once or reuse an exact-input, validated artifact; syntax-only repair, no retry."""
    try:
        messages = build_messages(story, expanded_story, beats, subject_definitions, canonical_data,
                                  visual_style=visual_style)
        def source_digest(source_messages):
            """<summary>Fingerprint the exact environment-planning inputs.</summary>"""
            return hashlib.sha256(json.dumps(
                {"version": VERSION, "messages": source_messages}, ensure_ascii=False, sort_keys=True,
            ).encode("utf-8")).hexdigest()

        source_hash = source_digest(messages)
        saved = None
        if path is not None and reuse_saved:
            try:
                saved = json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=_unique_object)
            except FileNotFoundError:
                pass
        if isinstance(saved, dict) and saved.get("version") == VERSION:
            accepted_hash = saved.get("source_sha256")
            if accepted_hash == source_hash or (
                "backgrounds" not in saved and accepted_hash == source_digest(build_messages(
                    story, expanded_story, beats, subject_definitions, canonical_data,
                    visual_style=visual_style, include_backgrounds=False))
            ):
                return project_artifact(saved)
        raw = llm_request(messages, response_format=None, parse_json_response=False,
                          single_content_attempt=True, max_retries=1, complete_prompt=True,
                          history_metadata={**(history_metadata or {}), "purpose": PURPOSE})
        result = parse_result(raw, expected_count=len(beats))
        if path is not None:
            artifact = {"version": VERSION, "source_sha256": source_hash, **result}
            _atomic_text(path, json.dumps(artifact, indent=2, ensure_ascii=False) + "\n")
        return result
    except Exception as error:
        raise EnvironmentInitializationError(f"Environment initialization failed: {error}") from error


def main():
    """Preview or run only P5 using accepted project inputs."""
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
    parser.add_argument("--visual-style", default=minimax.DEFAULT_VISUAL_STYLE)
    parser.add_argument("--output", help="Execute once and save accepted map here; omit to preview only.")
    args = parser.parse_args()
    story, _ = minimax.parse_story_beat_instructions(minimax.load_text_file(args.story))
    expanded = minimax.load_text_file(args.expanded_story, required=False) or story
    beats = minimax.load_beats(args.beats)
    subjects = minimax.load_text_file(args.subjects, required=False)
    canon = minimax.load_canonical_data(args.canonical_data)
    style = minimax.normalize_visual_style(args.visual_style)
    if not story or not beats:
        parser.error("An authored story and accepted beats are required.")
    if args.output is None:
        print(json.dumps(build_messages(story, expanded, beats, subjects, canon, visual_style=style),
                         indent=2, ensure_ascii=False))
        return
    with redirect_stdout(sys.stderr):
        initialize(story, expanded, beats, subjects, canon, visual_style=style,
                   llm_request=minimax.ask_llm, path=args.output, reuse_saved=False)
    print(Path(args.output).read_text(encoding="utf-8"), end="")


if __name__ == "__main__":
    main()
