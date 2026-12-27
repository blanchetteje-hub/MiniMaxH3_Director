"""Sequential D1/D3 calibration runner. No video rendering."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

from requests.exceptions import ConnectionError as RequestsConnectionError, Timeout as RequestsTimeout

from director_h3 import direct, format_h3
from director_h3_validation import validate, seed_calibration_state, _opening_facts, parse_result, apply_continuity
from llm_json import decode
from narrative_planning import _atomic_text
from prompt_loader import render_prompt


RECOVERY_PURPOSE = "director_h3_recovery"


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


def diagnose_failure(context, llm_request, beat_number):
    """<summary>Ask for one actionable correction or a rollback recommendation.</summary>"""
    messages = [
        {"role": "system", "content": render_prompt(RECOVERY_PURPOSE, "system")},
        {"role": "user", "content": render_prompt(
            RECOVERY_PURPOSE, "user", CONTEXT=json.dumps(context, ensure_ascii=False))},
    ]
    raw = llm_request(messages, response_format=None, parse_json_response=False,
                      single_content_attempt=True, max_retries=1, complete_prompt=True,
                      history_metadata={"purpose": RECOVERY_PURPOSE, "beat": beat_number})
    result = decode(raw, stage="D1 recovery") if isinstance(raw, str) else raw
    if not isinstance(result, dict) or set(result) != {"action", "diagnosis", "correction"}:
        raise ValueError("Recovery must return action, diagnosis and correction")
    if (result["action"] not in ("retry", "rollback")
            or any(not isinstance(result[key], str) or not result[key].strip()
                   for key in ("diagnosis", "correction"))):
        raise ValueError("Recovery needs a retry or rollback action and nonempty supporting text")
    if result["action"] == "rollback" and beat_number == 1:
        raise ValueError("Beat 1 has no accepted predecessor to roll back")
    return result


def is_connection_failure(error):
    """<summary>Recognize connection errors wrapped by the inference stages.</summary>"""
    while error is not None:
        if isinstance(error, (ConnectionError, TimeoutError, RequestsConnectionError, RequestsTimeout)):
            return True
        error = error.__cause__
    return False


def run(beats, characters, environment, references, duration, directory, *,
        llm_request, visual_style, no_music=False, attempts=3, first_prompt=None,
        first_report=None, on_accepted=None):
    """<summary>Save accepted prompts in order or pause at the last accepted beat.</summary>"""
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
    assignments = environment.get("beat_backgrounds")
    backgrounds = {line.split(" | ", 1)[0]: line for line in environment.get("backgrounds", [])}
    if assignments is not None and (len(assignments) != len(beats) or set(assignments) != set(backgrounds)):
        raise ValueError("Director requires one planned background per beat")
    checkpoint_inputs = {"input_sha256": fingerprint}
    if assignments is not None:
        checkpoint_inputs["beat_backgrounds"] = assignments
    if checkpoint.exists():
        saved = load(checkpoint)
        if saved["input_sha256"] != fingerprint:
            raise ValueError("Checkpoint inputs changed; use a new output directory")
        if saved.get("beat_backgrounds") != assignments:
            raise ValueError("Checkpoint background assignments changed")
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
        save(checkpoint, {**checkpoint_inputs, "completed": 0, "world_state": state})

    if on_accepted is not None:
        for n in range(1, completed + 1):
            on_accepted(n)
    cast = characters["characters"]
    setting = environment["setting_description"]
    for n in range(completed + 1, len(beats) + 1):
        if assignments is not None:
            setting = backgrounds[assignments[n-1]]
            if n > 1 and assignments[n-2] != assignments[n-1]:
                setting += (
                    f"\nThis beat starts on a hard cut from {assignments[n-2]}. "
                    "Stage this beat in the new background. Prior positions in the previous background "
                    "do not determine opening placement here. Preserve established character appearance and held objects."
                )
        prefix = directory / f"beat_{n:03d}"
        next_beat = beats[n] if n < len(beats) else ""
        feedback = ""
        failures = []
        pending_path = Path(str(prefix) + "_pending_d3.json")
        recovery_path = Path(str(prefix) + "_recovery.json")
        recovery = load(recovery_path) if recovery_path.is_file() else None
        start_attempt, pending = pending_candidate(prefix, fingerprint, attempts + 1)
        if recovery and recovery["status"] == "retrying" and pending is None:
            start_attempt = attempts + 1
        elif pending is None:
            # An older run may have stopped immediately after saving this verdict.
            for attempt in range(attempts, 0, -1):
                prior_report = Path(str(prefix) + f"_attempt_{attempt}_validation.json")
                if prior_report.is_file():
                    issues = load(prior_report)["issues"]
                    if any(issue["type"] == "opening_state_conflict" for issue in issues):
                        feedback = json.dumps(issues, ensure_ascii=False)
                    break
        for attempt in range(start_attempt, attempts + 2):
            recovering = attempt == attempts + 1
            if recovering:
                if attempt != start_attempt or not recovery:
                    previous = directory / f"beat_{n-1:03d}_h3.txt"
                    context = dict(beat_number=n, beat=beats[n-1], next_beat=next_beat,
                                   duration=duration, opening_state=state, characters=cast,
                                   environment=setting, references=references, no_music=no_music,
                                   visual_style=visual_style, failures=failures,
                                   previous_beat=beats[n-2] if n > 1 else None,
                                   previous_prompt=previous.read_text(encoding="utf-8") if n > 1 else None)
                    print(f"Beat {n}: diagnosing exhausted retries", flush=True)
                    try:
                        recommendation = diagnose_failure(context, llm_request, n)
                    except Exception as error:
                        save(recovery_path, dict(status="diagnosis_failed", error=str(error),
                                                 failures=failures, checkpoint_completed=n-1))
                        if is_connection_failure(error):
                            raise
                        print(f"Beat {n}: recovery diagnosis unavailable. See {recovery_path}", flush=True)
                        return None
                    recovery = dict(**recommendation, failures=failures, checkpoint_completed=n-1,
                                    status="retrying" if recommendation["action"] == "retry" else "rollback_recommended")
                    save(recovery_path, recovery)
                    if recovery["action"] == "rollback":
                        print(f"Beat {n}: rollback recommended. See {recovery_path}", flush=True)
                        return None
                feedback = recovery["correction"]
                print(f"Beat {n}/{len(beats)}, recovery attempt", flush=True)
            else:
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
                        failure = dict(attempt=attempt, stage="D1", error=str(error))
                        save(str(prefix) + f"_attempt_{attempt}_error.json", failure)
                        print(str(error), file=sys.stderr)
                        if is_connection_failure(error):
                            raise
                        if recovering:
                            save(recovery_path, {**recovery, "status": "retry_failed", "retry_failure": failure})
                            print(f"Beat {n}: recovery draft failed. See {recovery_path}", flush=True)
                            return None
                        failures.append(failure)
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
                    if recovering and not is_connection_failure(error):
                        failure = dict(attempt=attempt, stage="D3", error=str(error))
                        save(recovery_path, {**recovery, "status": "retry_failed", "retry_failure": failure})
                        print(f"Beat {n}: recovery verdict unavailable. See {recovery_path}", flush=True)
                        return None
                    raise RuntimeError(f"Beat {n}: D3 verdict unavailable; candidate saved without regeneration") from error
            save(str(prefix) + f"_attempt_{attempt}_validation.json", report)
            if not report["valid"]:
                pending_path.unlink(missing_ok=True)
                feedback = json.dumps(report["issues"], ensure_ascii=False)
                print(feedback, file=sys.stderr)
                failure = dict(attempt=attempt, stage="D3", candidate=candidate, issues=report["issues"])
                if recovering:
                    save(recovery_path, {**recovery, "status": "retry_failed", "retry_failure": failure})
                    print(f"Beat {n}: recovery draft rejected. See {recovery_path}", flush=True)
                    return None
                failures.append(failure)
                continue
            state = report["closing_state"]
            for warning in report["warnings"]:
                print(f"Continuity warning, beat {n}: {warning}", file=sys.stderr)
            _atomic_text(str(prefix) + "_h3.txt", candidate)
            save(str(prefix) + "_validation.json", report)
            save(str(prefix) + "_state.json", state)
            save(checkpoint, {**checkpoint_inputs, "completed": n, "world_state": state})
            pending_path.unlink(missing_ok=True)
            if recovering:
                save(recovery_path, {**recovery, "status": "accepted"})
            print(f"Beat {n} accepted; WorldState checkpoint saved.", flush=True)
            if on_accepted is not None:
                on_accepted(n)
            break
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
