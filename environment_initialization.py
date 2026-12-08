"""P5: one environment map, one inference, deterministic reference description."""
import hashlib
import json
from pathlib import Path

from narrative_planning import PlanningError, _atomic_text, _unique_object
from prompt_loader import render_prompt
from world_state import CAPABILITY_FIELDS, empty_world_state, seed_canonical_static_location_state

PURPOSE = "environment_architect"
VERSION = 1
_ROLES = {"fixture", "support", "fixture_support", "untracked"}
_MOBILITY = {"fixed", "movable", "unknown"}
_LOCATION_KEYS = {"name", "appearance", "dimensions", "circulation"}
_ITEM_KEYS = {"name", "type", "position", "dimensions", "appearance", "world_state_role", "mobility"}
_PLACEHOLDERS = {"unknown", "n/a", "none", "unspecified", "null", "tbd"}


class EnvironmentInitializationError(PlanningError):
    """Stop before direction: preserve accepted upstream planning artifacts."""


def build_messages(story, expanded_story, beats, subject_definitions="", canonical_data="", *, visual_style=""):
    return [
        {"role": "system", "content": render_prompt(PURPOSE, "system")},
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
    """Derive the empty 360 reference prose from exactly the map used by Director."""
    loc = state["location"]
    lines = [
        f"{loc['name']}: {loc['appearance']}. Dimensions: {loc['dimensions']}.",
    ]
    for label, entries in (("Fixed landmarks", state["anchors"]), ("Persistent objects", state["objects"])):
        if entries:
            lines.append(label + ":")
            for item in entries:
                lines.append(
                    f"- {item['name']} ({item['type']}): {item['appearance']}; "
                    f"position: {item['position']}; dimensions: {item['dimensions']}."
                )
    lines.append("Access and walking routes: " + loc["circulation"].rstrip(".") + ".")
    return "\n".join(lines)


def parse_result(raw):
    """Validate the map without asking another model; retain the existing state interface."""
    if isinstance(raw, str):
        raw = json.loads(raw, object_pairs_hook=_unique_object)
    if not isinstance(raw, dict) or set(raw) != {"overall_location", "location_state"}:
        raise ValueError("Expected exactly overall_location and location_state")
    overall = _text(raw["overall_location"], "overall_location")
    state = raw["location_state"]
    if not isinstance(state, dict) or set(state) != {"location", "anchors", "objects"}:
        raise ValueError("location_state needs exactly location, anchors and objects")
    loc = state["location"]
    if not isinstance(loc, dict) or set(loc) != _LOCATION_KEYS:
        raise ValueError(f"location needs exactly {sorted(_LOCATION_KEYS)}")
    result = {"location": {key: _text(value, f"location.{key}") for key, value in loc.items()},
              "anchors": [], "objects": []}
    names = set()
    for group in ("anchors", "objects"):
        if not isinstance(state[group], list):
            raise ValueError(f"{group} must be an array")
        for item in state[group]:
            if not isinstance(item, dict) or not _ITEM_KEYS <= set(item) or set(item) - _ITEM_KEYS - {"capabilities"}:
                raise ValueError(f"{group} item requires {sorted(_ITEM_KEYS)} and optional capabilities")
            row = {key: _text(item[key], f"{group}.{key}") for key in (
                "name", "type", "position", "dimensions", "appearance")}
            name_key = row["name"].casefold()
            if name_key in names:
                raise ValueError(f"Duplicate mapped item: {row['name']}")
            names.add(name_key)
            role, mobility = item["world_state_role"], item["mobility"]
            if not isinstance(role, str) or role not in _ROLES or not isinstance(mobility, str) or mobility not in _MOBILITY:
                raise ValueError(f"Invalid role or mobility for {row['name']}")
            if group == "anchors" and (role not in {"fixture", "fixture_support"} or mobility != "fixed"):
                raise ValueError(f"Anchor {row['name']} must be a fixed fixture")
            if role in {"fixture", "fixture_support"} and mobility != "fixed":
                raise ValueError(f"Fixture {row['name']} must be fixed")
            row.update(world_state_role=role, mobility=mobility)
            if "capabilities" in item:
                caps = item["capabilities"]
                if not isinstance(caps, dict) or set(caps) - CAPABILITY_FIELDS or any(type(v) is not bool for v in caps.values()):
                    raise ValueError(f"Invalid capabilities for {row['name']}")
                row["capabilities"] = dict(caps)
            result[group].append(row)
    # Verify acceptance against the actual WorldState registration boundary.
    seed_canonical_static_location_state(empty_world_state(), result)
    return {
        "overall_location": overall,
        "starting_location": result["location"]["name"],
        "location_state": result,
        "setting_description": describe_location(result),
    }


def initialize(story, expanded_story, beats, subject_definitions="", canonical_data="", *,
               visual_style="", llm_request, path=None, reuse_saved=True, history_metadata=None):
    """Run once or reuse an exact-input, validated artifact; never auto-repair or retry."""
    try:
        messages = build_messages(story, expanded_story, beats, subject_definitions, canonical_data,
                                  visual_style=visual_style)
        source_hash = hashlib.sha256(json.dumps(
            {"version": VERSION, "messages": messages}, ensure_ascii=False, sort_keys=True,
        ).encode("utf-8")).hexdigest()
        saved = None
        if path is not None and reuse_saved:
            try:
                saved = json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=_unique_object)
            except FileNotFoundError:
                pass
        if isinstance(saved, dict) and saved.get("version") == VERSION and saved.get("source_sha256") == source_hash:
            result = parse_result({key: saved[key] for key in ("overall_location", "location_state")})
            expected = {"version": VERSION, "source_sha256": source_hash, **result}
            if saved != expected:
                raise ValueError("Environment checkpoint does not match its canonical map")
            return result
        raw = llm_request(messages, response_format=None, parse_json_response=False,
                          single_content_attempt=True, max_retries=1, complete_prompt=True,
                          history_metadata={**(history_metadata or {}), "purpose": PURPOSE})
        result = parse_result(raw)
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
