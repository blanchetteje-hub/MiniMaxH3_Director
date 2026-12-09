"""Sequential D1/D3 calibration runner. No video rendering."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

from director_h3 import direct, format_h3
from director_h3_validation import validate, seed_calibration_state, _opening_facts, parse_result
from narrative_planning import _atomic_text
from world_state import (reduce_world_state, validate_world_state,
                         build_state_action_only_contract, parse_and_dry_run_state_actions)


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def save(path, value):
    _atomic_text(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def run(beats, characters, environment, references, duration, directory, *,
        llm_request, visual_style, no_music=False, attempts=3, first_prompt=None,
        first_report=None):
    if not beats or attempts < 1:
        raise ValueError("A nonempty beat plan and positive attempt count are required")
    if (first_prompt is None) != (first_report is None):
        raise ValueError("Supply both saved Beat 1 prompt and report, or neither")
    directory = Path(directory)
    checkpoint = directory / "checkpoint.json"
    inputs = [beats, characters, environment, references, duration, visual_style, no_music]
    fingerprint = hashlib.sha256(json.dumps(inputs, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    if checkpoint.exists():
        saved = load(checkpoint)
        if saved["input_sha256"] != fingerprint:
            raise ValueError("Checkpoint inputs changed; use a new output directory")
        completed = saved["completed"]
        state = saved["world_state"]
        if type(completed) is not int or not 0 <= completed <= len(beats):
            raise ValueError("Invalid completed beat count")
        validate_world_state(state)
        for n in range(1, completed + 1):
            for suffix in ("h3.txt", "validation.json", "state.json"):
                if not (directory / f"beat_{n:03d}_{suffix}").is_file():
                    raise ValueError(f"Missing accepted artifact for beat {n}")
        if completed and load(directory / f"beat_{completed:03d}_state.json") != state:
            raise ValueError("Checkpoint differs from saved closing state")
    else:
        completed = 0
        state = seed_calibration_state(characters, environment)
        save(directory / "opening_state.json", state)
        save(checkpoint, {"input_sha256": fingerprint, "completed": 0, "world_state": state})

    cast = characters["characters"]
    setting = environment["setting_description"]
    for n in range(completed + 1, len(beats) + 1):
        prefix = directory / f"beat_{n:03d}"
        next_beat = beats[n] if n < len(beats) else ""
        for attempt in range(1, attempts + 1):
            print(f"Beat {n}/{len(beats)}, attempt {attempt}/{attempts}", flush=True)
            if n == 1 and attempt == 1 and first_prompt is not None:
                candidate = first_prompt
                report = parse_result({k: first_report[k] for k in ("valid", "issues", "state_actions")})
                if not report["valid"]:
                    raise ValueError("Saved Beat 1 report was rejected by D3")
                contract = build_state_action_only_contract(state)
                dry = parse_and_dry_run_state_actions(
                    state, {"state_actions": report["state_actions"]},
                    segment_number=n, name_resolution=contract["name_resolution"],
                    semantic_validated=True)
                report["dry_run"] = {"accepted": dry["accepted"], "resolved_actions": dry["state_actions"]}
            else:
                try:
                    candidate = format_h3(direct(
                        beats[n-1], duration, cast, _opening_facts(state, beat_number=n),
                        setting, references, llm_request=llm_request, beat_number=n,
                        visual_style=visual_style, no_music=no_music))
                except Exception as error:
                    save(str(prefix) + f"_attempt_{attempt}_error.json", {"stage": "D1", "error": str(error)})
                    print(str(error), file=sys.stderr)
                    continue
                _atomic_text(str(prefix) + f"_attempt_{attempt}_h3.txt", candidate)
                try:
                    report = validate(beats[n-1], next_beat, cast, references, state,
                                      setting, candidate, llm_request=llm_request, beat_number=n)
                except Exception as error:
                    save(str(prefix) + f"_attempt_{attempt}_error.json", {"stage": "D3", "error": str(error)})
                    print(str(error), file=sys.stderr)
                    continue
            save(str(prefix) + f"_attempt_{attempt}_validation.json", report)
            if not report["valid"] or not (report.get("dry_run") or {}).get("accepted"):
                print(json.dumps(report, ensure_ascii=False), file=sys.stderr)
                if any(i["type"] == "opening_state_conflict" for i in report["issues"]):
                    raise RuntimeError(f"Beat {n}: upstream opening state conflict; checkpoint preserved")
                continue
            reduced = reduce_world_state(state, report["dry_run"]["resolved_actions"], segment_number=n)
            if not reduced.committed:
                raise RuntimeError(f"Beat {n}: reducer rejected validated actions")
            state = reduced.world_state
            validate_world_state(state)
            _atomic_text(str(prefix) + "_h3.txt", candidate)
            save(str(prefix) + "_validation.json", report)
            save(str(prefix) + "_state.json", state)
            save(checkpoint, {"input_sha256": fingerprint, "completed": n, "world_state": state})
            print(f"Beat {n} accepted; WorldState checkpoint saved.", flush=True)
            break
        else:
            raise RuntimeError(f"Beat {n} failed after {attempts} attempts; rerun to resume")
    return state


def main():
    import minimax
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--duration", type=float, required=True)
    parser.add_argument("--beats", default=minimax.BEATS_FILE)
    parser.add_argument("--characters", default=minimax.CHARACTER_CANON_FILE)
    parser.add_argument("--environment", default=minimax.ENVIRONMENT_CANON_FILE)
    parser.add_argument("--subjects", default=minimax.SUBJECT_DEFINITIONS_FILE)
    parser.add_argument("--references")
    parser.add_argument("--visual-style", default=minimax.DEFAULT_VISUAL_STYLE)
    parser.add_argument("--no-music", action="store_true")
    parser.add_argument("--attempts", type=int, default=3)
    parser.add_argument("--output-dir", default="data/director_sequence")
    parser.add_argument("--first-prompt")
    parser.add_argument("--first-report")
    args = parser.parse_args()
    refs = minimax.load_text_file(args.subjects, required=False)
    if args.references:
        refs += "\n" + Path(args.references).read_text(encoding="utf-8")
    run(minimax.load_beats(args.beats), load(args.characters), load(args.environment),
        refs, args.duration, args.output_dir, llm_request=minimax.ask_llm,
        visual_style=minimax.normalize_visual_style(args.visual_style),
        no_music=args.no_music, attempts=args.attempts,
        first_prompt=Path(args.first_prompt).read_text(encoding="utf-8") if args.first_prompt else None,
        first_report=load(args.first_report) if args.first_report else None)


if __name__ == "__main__":
    main()
