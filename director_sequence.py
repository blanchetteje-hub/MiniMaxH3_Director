"""Sequential D1/D3 calibration runner. No video rendering."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

from director_h3 import direct, format_h3
from director_h3_validation import validate, seed_calibration_state, _opening_facts, parse_result, apply_continuity
from narrative_planning import _atomic_text


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def save(path, value):
    _atomic_text(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def pending_candidate(prefix, fingerprint, attempts):
    """Find a saved candidate awaiting D3, including pre-retry run artifacts."""
    marker = Path(str(prefix) + "_pending_d3.json")
    if marker.exists():
        pending = load(marker)
        attempt = pending["attempt"]
        if pending["input_sha256"] != fingerprint or type(attempt) is not int or not 1 <= attempt <= attempts:
            raise ValueError("Pending D3 candidate does not match this run")
        candidate = Path(str(prefix) + f"_attempt_{attempt}_h3.txt").read_text(encoding="utf-8")
        if hashlib.sha256(candidate.encode()).hexdigest() != pending["candidate_sha256"]:
            raise ValueError("Pending D3 candidate changed; refusing to validate modified content")
        return attempt, candidate
    # Older runs saved the candidate and a D3 error but no pending marker.
    for attempt in range(attempts, 0, -1):
        stem = str(prefix) + f"_attempt_{attempt}"
        error = Path(stem + "_error.json")
        candidate = Path(stem + "_h3.txt")
        if error.is_file() and candidate.is_file() and not Path(stem + "_validation.json").exists():
            if load(error).get("stage") == "D3":
                return attempt, candidate.read_text(encoding="utf-8")
    return 1, None


def run(beats, characters, environment, references, duration, directory, *,
        llm_request, visual_style, no_music=False, attempts=3, first_prompt=None,
        first_report=None, on_accepted=None):
    if not beats or attempts < 1:
        raise ValueError("A nonempty beat plan and positive attempt count are required")
    if first_report is not None and "continuity" not in first_report:
        raise ValueError("Old physical-action report cannot seed simplified continuity; rerun without --first-report and --first-prompt")
    if (first_prompt is None) != (first_report is None):
        raise ValueError("Supply both saved Beat 1 prompt and report, or neither")
    directory = Path(directory)
    checkpoint = directory / "checkpoint.json"
    inputs = ["visual-continuity-v1", beats, characters, environment, references, duration, visual_style, no_music]
    fingerprint = hashlib.sha256(json.dumps(inputs, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    if checkpoint.exists():
        saved = load(checkpoint)
        if saved["input_sha256"] != fingerprint:
            raise ValueError("Checkpoint inputs changed; use a new output directory")
        completed = saved["completed"]
        state = saved["world_state"]
        if type(completed) is not int or not 0 <= completed <= len(beats):
            raise ValueError("Invalid completed beat count")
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

    if on_accepted is not None:
        for n in range(1, completed + 1):
            on_accepted(n)
    cast = characters["characters"]
    setting = environment["setting_description"]
    for n in range(completed + 1, len(beats) + 1):
        prefix = directory / f"beat_{n:03d}"
        next_beat = beats[n] if n < len(beats) else ""
        feedback = ""
        pending_path = Path(str(prefix) + "_pending_d3.json")
        start_attempt, pending = pending_candidate(prefix, fingerprint, attempts)
        for attempt in range(start_attempt, attempts + 1):
            print(f"Beat {n}/{len(beats)}, attempt {attempt}/{attempts}", flush=True)
            if n == 1 and attempt == 1 and first_prompt is not None and pending is None:
                candidate = first_prompt
                report = parse_result({k: first_report[k] for k in ("valid", "issues", "continuity")})
                if not report["valid"]:
                    raise ValueError("Saved Beat 1 report was rejected by D3")
                state_update, warnings = apply_continuity(state, report["continuity"])
                report.update(closing_state=state_update, warnings=warnings)
            else:
                if pending is not None:
                    candidate = pending
                    pending = None
                    print(f"Beat {n}: resuming saved D1 candidate for D3 validation", flush=True)
                else:
                    try:
                        candidate = format_h3(direct(
                            beats[n-1], duration, cast, _opening_facts(state, beat_number=n),
                            setting, references, llm_request=llm_request, beat_number=n,
                            visual_style=visual_style, no_music=no_music, feedback=feedback))
                    except Exception as error:
                        save(str(prefix) + f"_attempt_{attempt}_error.json", {"stage": "D1", "error": str(error)})
                        print(str(error), file=sys.stderr)
                        feedback = str(error)
                        continue
                    _atomic_text(str(prefix) + f"_attempt_{attempt}_h3.txt", candidate)
                save(pending_path, {"input_sha256": fingerprint, "attempt": attempt,
                                    "candidate_sha256": hashlib.sha256(candidate.encode()).hexdigest()})
                try:
                    report = validate(beats[n-1], next_beat, cast, references, state,
                                      setting, candidate, llm_request=llm_request, beat_number=n,
                                      diagnostics_dir=directory/"d3_rejections"/f"beat_{n:03d}_d1_{attempt}")
                except Exception as error:
                    save(str(prefix) + f"_attempt_{attempt}_error.json", {"stage": "D3", "error": str(error)})
                    raise RuntimeError(f"Beat {n}: D3 verdict unavailable; candidate saved without regeneration") from error
            save(str(prefix) + f"_attempt_{attempt}_validation.json", report)
            if not report["valid"]:
                pending_path.unlink(missing_ok=True)
                feedback = json.dumps(report["issues"], ensure_ascii=False)
                print(feedback, file=sys.stderr)
                if any(i["type"] == "opening_state_conflict" for i in report["issues"]):
                    raise RuntimeError(f"Beat {n}: upstream opening state conflict; checkpoint preserved")
                continue
            state = report["closing_state"]
            for warning in report["warnings"]:
                print(f"Continuity warning, beat {n}: {warning}", file=sys.stderr)
            _atomic_text(str(prefix) + "_h3.txt", candidate)
            save(str(prefix) + "_validation.json", report)
            save(str(prefix) + "_state.json", state)
            save(checkpoint, {"input_sha256": fingerprint, "completed": n, "world_state": state})
            pending_path.unlink(missing_ok=True)
            print(f"Beat {n} accepted; WorldState checkpoint saved.", flush=True)
            if on_accepted is not None:
                on_accepted(n)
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
    parser.add_argument("--output-dir", default="data/director_sequence_simple")
    parser.add_argument("--first-prompt")
    parser.add_argument("--first-report")
    args = parser.parse_args()
    refs = minimax.load_text_file(args.subjects, required=False)
    if args.references:
        refs += "\n" + Path(args.references).read_text(encoding="utf-8")
    from character_initialization import reference_definitions
    characters = load(args.characters)
    refs = reference_definitions(characters, refs)
    run(minimax.load_beats(args.beats), characters, load(args.environment),
        refs, args.duration, args.output_dir, llm_request=minimax.ask_llm,
        visual_style=minimax.normalize_visual_style(args.visual_style),
        no_music=args.no_music, attempts=args.attempts,
        first_prompt=Path(args.first_prompt).read_text(encoding="utf-8") if args.first_prompt else None,
        first_report=load(args.first_report) if args.first_report else None)


if __name__ == "__main__":
    main()
