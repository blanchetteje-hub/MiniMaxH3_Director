"""P5: one environment map, one inference, deterministic reference description."""
import hashlib
import json
import math
from pathlib import Path

from narrative_planning import PlanningError, _atomic_text, _unique_object
from prompt_loader import render_prompt
from world_state import CAPABILITY_FIELDS, empty_world_state, seed_canonical_static_location_state

PURPOSE = "environment_architect"
VERSION = 2
_ROLES = {"fixture", "support", "fixture_support", "untracked"}
_MOBILITY = {"fixed", "movable", "unknown"}
_LOCATION_KEYS = {"name", "appearance", "size"}
_ITEM_KEYS = {"name", "type", "bounds", "appearance", "solid", "access", "world_state_role", "mobility"}
_ITEM_OPTIONAL = {"capabilities", "attached_to", "facing"}
_SIDES = {"north", "south", "east", "west"}
_EPS = 1e-7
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


def _numbers(value, count, label):
    if (not isinstance(value, list) or len(value) != count
            or any(type(v) not in (int, float) or not math.isfinite(v) or v < 0 for v in value)):
        raise ValueError(f"{label} must contain {count} finite nonnegative numbers")
    return list(value)


def _bounds(value, size, label, *, plane=False):
    box = _numbers(value, 6, label)
    extents = box[3:]
    if extents[2] <= 0 or (not plane and min(extents[:2]) <= 0) or max(extents[:2]) <= 0:
        raise ValueError(f"{label} must have positive extents (wall features may be planar)")
    if any(box[i] + extents[i] > size[i] + _EPS for i in range(3)):
        raise ValueError(f"{label} lies outside location size")
    return box


def _overlap(a, b, axis):
    return min(a[axis] + a[axis + 3], b[axis] + b[axis + 3]) - max(a[axis], b[axis])


def _intersects(a, b):
    # Plane features (walls) obstruct if they cut through the interior of a solid volume.
    for i in range(3):
        if _overlap(a, b, i) > _EPS:
            continue
        if a[i + 3] == b[i + 3] == 0 and abs(a[i] - b[i]) <= _EPS:
            continue
        if a[i + 3] == 0 and b[i] + _EPS < a[i] < b[i] + b[i + 3] - _EPS:
            continue
        if b[i + 3] == 0 and a[i] + _EPS < b[i] < a[i] + a[i + 3] - _EPS:
            continue
        return False
    return True


def _touches(a, b):
    return all(_overlap(a, b, i) >= -_EPS for i in range(3))


def _approach(item, route, side):
    axis = 0 if side in {"east", "west"} else 1
    positive = side in {"east", "north"}
    item_edge = item[axis] + (item[axis + 3] if positive else 0)
    route_edge = route[axis] + (0 if positive else route[axis + 3])
    return (abs(item_edge - route_edge) <= _EPS
            and _overlap(item, route, 1 - axis) > _EPS
            and _overlap(item, route, 2) > _EPS)


def _m(n):
    return f"{(0 if abs(n) <= _EPS else n):.6g} m"


def _dimensions(box):
    if box[3] == 0:
        return f"{_m(box[4])} wide along north-south × {_m(box[5])} high"
    if box[4] == 0:
        return f"{_m(box[3])} wide along east-west × {_m(box[5])} high"
    return f"{_m(box[3])} east-west × {_m(box[4])} north-south × {_m(box[5])} high"


def _position(box, size):
    x, y, z, w, d, h = box
    if w == 0:
        region = ("west boundary" if x == 0 else "east boundary" if abs(x-size[0]) <= _EPS
                  else "north-south interior plane")
    elif d == 0:
        region = ("south boundary" if y == 0 else "north boundary" if abs(y-size[1]) <= _EPS
                  else "east-west interior plane")
    else:
        ew = "west" if x + w/2 < size[0]/3 else "east" if x + w/2 > size[0]*2/3 else ""
        ns = "south" if y + d/2 < size[1]/3 else "north" if y + d/2 > size[1]*2/3 else ""
        region = (ns + ew or "central") + " area"
    east, north = max(0, size[0]-x-w), max(0, size[1]-y-d)
    ew_offset = f"west edge {_m(x)} from west boundary" if x <= east else f"east edge {_m(east)} from east boundary"
    ns_offset = f"south edge {_m(y)} from south boundary" if y <= north else f"north edge {_m(north)} from north boundary"
    return (f"{region}; {ew_offset}; {ns_offset}; "
            + (f"base {_m(z)} above ground" if z else "at ground level"))


def describe_location(state):
    """Render the exact numerical map as plain physical descriptions for H3 and Director."""
    loc = state["location"]
    lines = [f"{loc['name']}: {loc['appearance'].rstrip('.')}. Dimensions: {loc['dimensions']}."]
    for label, entries in (("Fixed landmarks", state["anchors"]), ("Persistent objects", state["objects"])):
        if entries:
            lines.append(label + ":")
            for item in entries:
                lines.append(f"- {item['name']} ({item['type']}): {item['appearance'].rstrip('.')}; "
                             f"{item['position']}; {item['dimensions']}.")
    lines.append("Access and walking routes: " + loc["circulation"].rstrip(".") + ".")
    return "\n".join(lines)


def _connected(a, b):
    return (abs(a[2] - b[2]) <= _EPS
            and _overlap(a, b, 0) >= -_EPS
            and _overlap(a, b, 1) >= -_EPS
            and max(_overlap(a, b, 0), _overlap(a, b, 1)) > _EPS)


def _validate_geometry(state):
    size = state["location"]["size"]
    items = {row["name"]: row for row in state["anchors"] + state["objects"]}
    routes = {row["name"]: row["bounds"] for row in state["walkways"]}
    ancestors = {}
    for name, item in items.items():
        chain = set()
        current = name
        while "attached_to" in items[current]:
            parent = items[current]["attached_to"]
            if parent not in items or parent == name or parent in chain:
                raise ValueError(f"Invalid attachment chain for {name}: {parent}")
            if not _touches(items[current]["bounds"], items[parent]["bounds"]):
                raise ValueError(f"{current} does not touch its attachment parent {parent}")
            chain.add(parent)
            current = parent
        ancestors[name] = chain
        for side, route in item["access"].items():
            if route not in routes or not any(
                    _approach(items[approach_name]["bounds"], routes[route], side)
                    for approach_name in (name, *chain)):
                raise ValueError(f"{name}: {side} access does not touch walkway {route}")
        if item.get("capabilities", {}).get("openable") and item["bounds"][2] == 0 and not item["access"]:
            raise ValueError(f"{name}: ground-level opening needs a walkway")
    solids = [row for row in items.values() if row["solid"]]
    for i, left in enumerate(solids):
        for right in solids[i+1:]:
            a, b = left["name"], right["name"]
            if a in ancestors[b] or b in ancestors[a]:
                continue
            if left["bounds"] == right["bounds"] or _intersects(left["bounds"], right["bounds"]):
                raise ValueError(f"Overlapping solid items: {a} and {b}")
    for name, bounds in routes.items():
        for item in solids:
            if _intersects(bounds, item["bounds"]):
                raise ValueError(f"Walkway {name} intersects solid item {item['name']}")
    # Each floor's routes must be connected with positive width, not just at a corner.
    levels = {}
    for name, box in routes.items():
        levels.setdefault(box[2], []).append(name)
    for names in levels.values():
        reached = {names[0]}
        while True:
            next_names = {name for name in names if any(
                _connected(routes[name], routes[r]) for r in reached)}
            if next_names == reached:
                break
            reached = next_names
        if len(reached) != len(names):
            raise ValueError("Disconnected walkways: " + ", ".join(sorted(set(names) - reached)))
    if items and not routes:
        raise ValueError("Mapped location needs at least one clear walking zone")


def parse_result(raw, *, saved=False):
    """Validate geometry and derive the legacy consumer fields from numerical facts only."""
    if isinstance(raw, str):
        raw = json.loads(raw, object_pairs_hook=_unique_object)
    if not isinstance(raw, dict) or set(raw) != {"overall_location", "location_state"}:
        raise ValueError("Expected exactly overall_location and location_state")
    overall = _text(raw["overall_location"], "overall_location")
    state = raw["location_state"]
    if not isinstance(state, dict) or set(state) != {"location", "anchors", "objects", "walkways"}:
        raise ValueError("location_state needs exactly location, anchors, objects and walkways")
    loc = state["location"]
    if not isinstance(loc, dict) or set(loc) != _LOCATION_KEYS | ({"dimensions", "circulation"} if saved else set()):
        raise ValueError(f"location needs exactly {sorted(_LOCATION_KEYS)}")
    size = _numbers(loc["size"], 3, "location.size")
    if min(size) <= 0:
        raise ValueError("location size must be positive")
    result = {"location": {"name": _text(loc["name"], "location.name"),
                           "appearance": _text(loc["appearance"], "location.appearance"),
                           "size": size}, "anchors": [], "objects": [], "walkways": []}
    names = set()
    for group in ("anchors", "objects"):
        if not isinstance(state[group], list):
            raise ValueError(f"{group} must be an array")
        for item in state[group]:
            derived = {"position", "dimensions"} if saved else set()
            if not isinstance(item, dict) or not (_ITEM_KEYS | derived) <= set(item) or set(item) - _ITEM_KEYS - _ITEM_OPTIONAL - derived:
                raise ValueError(f"{group} item requires {sorted(_ITEM_KEYS)} and optional {sorted(_ITEM_OPTIONAL)}")
            row = {key: _text(item[key], f"{group}.{key}") for key in ("name", "type", "appearance")}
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
            row["bounds"] = _bounds(item["bounds"], size, row["name"], plane=group == "anchors")
            if type(item["solid"]) is not bool:
                raise ValueError(f"{row['name']}: solid must be boolean")
            row["solid"] = item["solid"]
            if not row["solid"] and role in {"support", "fixture_support"}:
                raise ValueError(f"{row['name']}: physical support must be solid")
            access = item["access"]
            if not isinstance(access, dict) or set(access) - _SIDES:
                raise ValueError(f"{row['name']}: access must map compass sides to walkways")
            row["access"] = {side: _text(route, "access route") for side, route in access.items()}
            if "attached_to" in item:
                row["attached_to"] = _text(item["attached_to"], "attached_to")
            if "facing" in item:
                if not isinstance(item["facing"], str) or item["facing"] not in _SIDES:
                    raise ValueError(f"{row['name']}: invalid facing")
                row["facing"] = item["facing"]
            if "capabilities" in item:
                caps = item["capabilities"]
                if not isinstance(caps, dict) or set(caps) - CAPABILITY_FIELDS or any(type(v) is not bool for v in caps.values()):
                    raise ValueError(f"Invalid capabilities for {row['name']}")
                row["capabilities"] = dict(caps)
            result[group].append(row)
    if not isinstance(state["walkways"], list):
        raise ValueError("walkways must be an array")
    for route in state["walkways"]:
        if not isinstance(route, dict) or set(route) != {"name", "bounds"}:
            raise ValueError("walkway requires name and bounds")
        name = _text(route["name"], "walkway.name")
        if name.casefold() in names:
            raise ValueError(f"Duplicate map name: {name}")
        names.add(name.casefold())
        result["walkways"].append({"name": name, "bounds": _bounds(route["bounds"], size, name)})
    _validate_geometry(result)
    result["location"]["dimensions"] = _dimensions([0, 0, 0, *size])
    access_notes = {route["name"]: [] for route in result["walkways"]}
    for item in result["anchors"] + result["objects"]:
        item["position"] = _position(item["bounds"], size)
        if "facing" in item:
            item["position"] += "; faces " + item["facing"]
        if "attached_to" in item:
            item["position"] += "; attached to " + item["attached_to"]
        item["dimensions"] = _dimensions(item["bounds"])
        for side, route in item["access"].items():
            access_notes[route].append(f"{side} side of {item['name']}")
    descriptions = []
    for route in result["walkways"]:
        box = route["bounds"]
        note = f"{route['name']}: {_position(box, size)}; clear space {_dimensions(box)}"
        if access_notes[route["name"]]:
            note += "; reaches " + " and ".join(access_notes[route["name"]])
        adjacent = [other["name"] for other in result["walkways"]
                    if other["name"] != route["name"] and _connected(box, other["bounds"])]
        if adjacent:
            note += "; connects to " + " and ".join(adjacent)
        descriptions.append(note)
    result["location"]["circulation"] = ". ".join(descriptions) or "No mapped obstacles or designated routes"
    seed_canonical_static_location_state(empty_world_state(), result)
    return {"overall_location": overall, "starting_location": result["location"]["name"],
            "location_state": result, "setting_description": describe_location(result)}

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
            result = parse_result({key: saved[key] for key in ("overall_location", "location_state")}, saved=True)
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
