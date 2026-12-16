"""D3 cinematic validation and advisory closing-state continuity."""
import json
import uuid
from copy import deepcopy
from pathlib import Path

from narrative_planning import _atomic_text
from llm_json import decode
from prompt_loader import render_prompt

PURPOSE = "director_h3_validation"
MAX_VERDICT_ATTEMPTS = 3
ISSUE_TYPES = {"beat_execution", "opening_state_conflict", "identity_presence",
               "physical_continuity", "unauthorized_change"}
CHARACTER_FIELDS = {"presence", "location", "posture", "held_objects", "appearance_changes"}
OBJECT_FIELDS = {"location", "appearance_changes"}


def seed_calibration_state(characters, environment):
    """Copy explicit starting facts; do not interpret or classify natural language."""
    state = {"characters": {}, "objects": {}, "environment_changes": {}}
    for row in characters["opening_presence"]:
        facts = {"presence": row["status"]}
        if row["initial_state"]:
            facts["location"] = environment["starting_location"]
            facts["opening_description"] = row["initial_state"]
        state["characters"][row["name"]] = facts
    return state


def _opening_facts(state, *, beat_number):
    return json.dumps(state, ensure_ascii=False, separators=(",", ":"))


def apply_continuity(state, updates):
    """Merge independently valid facts; preserve previous facts on malformed updates."""
    result = deepcopy(state)
    warnings = []
    if not isinstance(updates, dict):
        return result, ["Continuity update must be an object; previous state retained."]
    for category, entries in updates.items():
        if category not in ("characters", "objects", "environment_changes") or not isinstance(entries, dict):
            warnings.append(f"Ignored invalid continuity category: {category}")
            continue
        for name, facts in entries.items():
            if not isinstance(name, str) or not name.strip():
                warnings.append(f"Ignored blank {category} name")
                continue
            if category == "environment_changes":
                if isinstance(facts, str) and facts.strip():
                    result[category][name] = facts.strip()
                else:
                    warnings.append(f"Ignored invalid environmental fact: {name}")
                continue
            if category == "characters" and name not in result[category]:
                warnings.append(f"Ignored unknown character: {name}")
                continue
            if not isinstance(facts, dict):
                warnings.append(f"Ignored invalid facts for {name}")
                continue
            allowed = CHARACTER_FIELDS if category == "characters" else OBJECT_FIELDS
            accepted = {}
            for field, value in facts.items():
                valid = field in allowed and isinstance(value, str) and bool(value.strip())
                if field == "presence":
                    valid = isinstance(value, str) and value in ("present", "absent", "unknown")
                elif field == "held_objects":
                    valid = isinstance(value, list) and all(isinstance(v, str) and v.strip() for v in value)
                if valid:
                    accepted[field] = value.strip() if isinstance(value, str) else value[:]
                else:
                    warnings.append(f"Ignored invalid continuity fact: {name}.{field}")
            if accepted:
                entry = result[category].setdefault(name, {})
                entry.update(accepted)
                entry.pop("opening_description", None)
    return result, warnings


def build_messages(beat, next_beat, characters, references, opening_state, environment,
                   candidate, *, beat_number=1):
    return [
        {"role": "system", "content": render_prompt(PURPOSE, "system")},
        {"role": "user", "content": render_prompt(
            PURPOSE, "user", BEAT_NUMBER=str(beat_number), BEAT=beat,
            NEXT_BEAT=next_beat or "None.", CHARACTERS_AND_REFERENCES=json.dumps(characters, ensure_ascii=False) + "\n" + references,
            OPENING_STATE=_opening_facts(opening_state, beat_number=beat_number),
            ENVIRONMENT=environment, CANDIDATE=candidate)},
    ]


def parse_result(raw):
    if isinstance(raw, str):
        raw = decode(raw, stage="D3")
    if not isinstance(raw, dict) or type(raw.get("valid")) is not bool:
        raise ValueError("D3 must return a boolean cinematic verdict")
    issues = raw.get("issues")
    if not isinstance(issues, list):
        raise ValueError("D3 issues must be an array")
    if raw["valid"] and issues:
        raise ValueError("Accepted cinematic cannot contain rejection issues")
    if not raw["valid"]:
        if not issues or any(not isinstance(i, dict) or not isinstance(i.get("type"), str) or i["type"] not in ISSUE_TYPES
            or any(not isinstance(i.get(k), str) or not i[k].strip() for k in ("evidence", "correction"))
            for i in issues):
            raise ValueError("Rejected cinematic requires actionable cinematic issues")
    return {"valid": raw["valid"], "issues": issues, "continuity": raw.get("continuity")}


def validate(beat, next_beat, characters, references, opening_state, environment,
             candidate, *, llm_request, beat_number=1, diagnostics_dir=None):
    """Retry malformed verdicts only. A valid negative verdict belongs to D1."""
    original = build_messages(beat, next_beat, characters, references, opening_state,
                              environment, candidate, beat_number=beat_number)
    messages = original
    batch = Path(diagnostics_dir) / uuid.uuid4().hex if diagnostics_dir is not None else None
    for attempt in range(1, MAX_VERDICT_ATTEMPTS + 1):
        # Transport errors propagate; never mistake them for a cinematic rejection.
        raw = llm_request(messages, response_format=None, parse_json_response=False,
                          single_content_attempt=True, max_retries=1, complete_prompt=True,
                          history_metadata={"purpose": PURPOSE, "beat": beat_number,
                                            "verdict_attempt": attempt})
        try:
            report = parse_result(raw)
        except ValueError as error:
            if batch is not None:
                _atomic_text(batch / f"attempt-{attempt}.json", json.dumps(
                    {"beat": beat_number, "attempt": attempt, "error": str(error),
                     "response": raw}, ensure_ascii=False, indent=2) + "\n")
            print(f"D3 beat {beat_number}, verdict attempt {attempt}/{MAX_VERDICT_ATTEMPTS} rejected: {error}",
                  flush=True)
            if attempt == MAX_VERDICT_ATTEMPTS:
                raise ValueError(f"D3 verdict unavailable after {MAX_VERDICT_ATTEMPTS} attempts: {error}") from error
            rejected = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
            messages = original + [
                {"role": "assistant", "content": rejected},
                {"role": "user", "content": render_prompt(
                    "director_h3_validation_correction", "user", ERROR=str(error))},
            ]
        else:
            if report["valid"]:
                state, warnings = apply_continuity(opening_state, report["continuity"])
            else:
                state, warnings = deepcopy(opening_state), []
            return {**report, "closing_state": state, "warnings": warnings}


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
    from character_initialization import reference_definitions
    refs = reference_definitions(characters, refs)
    candidate = Path(args.prompt).read_text(encoding="utf-8")
    inputs = (beats[args.beat - 1], beats[args.beat] if args.beat < len(beats) else "",
              characters["characters"], refs, state, env["setting_description"], candidate)
    if args.preview:
        messages = build_messages(*inputs, beat_number=args.beat)
        print(json.dumps(messages, indent=2, ensure_ascii=False))
        return 0
    try:
        with redirect_stdout(sys.stderr):
            report = validate(*inputs, llm_request=minimax.ask_llm, beat_number=args.beat,
                diagnostics_dir=Path(args.prompt).parent / "d3_rejections")
    except ValueError as error:
        # An exhausted validation request is not a negative cinematic verdict.
        # Never reinterpret prose or fabricate state actions.
        report = {"valid": None, "issues": [], "continuity": {}, "warnings": [],
                  "error": f"D3 response or input rejected: {error}"}
    output = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    if args.output:
        _atomic_text(args.output, output)
    print(output, end="")
    return 0 if report["valid"] is True else 1


if __name__ == "__main__":
    raise SystemExit(main())
