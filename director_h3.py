"""D1: a single complete H3 prompt request, independently testable."""
import json
import math
from pathlib import Path
import re

from narrative_planning import PlanningError, _atomic_text, _unique_object
from prompt_loader import render_prompt

PURPOSE = "director_h3"
FIELDS = ("subject_definitions", "retention_analysis", "detailed_description",
          "overall_soundscape", "non_diegetic_music")
_TIME = re.compile(r"(?m)^At (\d{2,}):(\d{2})\.(\d{3}) seconds,\s*([^\n]+)")
_TAG = re.compile(r"<(?:Subject|Picture|Video)\s+\d+>", re.I)


class DirectorH3Error(PlanningError):
    """A rejected D1 result; do not substitute another creative operation."""


def build_messages(beat, duration, characters, opening_state, environment, references,
                   *, beat_number=1, visual_style="Live-action cinematic", no_music=False):
    if not isinstance(beat, str) or not beat.strip():
        raise ValueError("A beat is required")
    if type(duration) not in (int, float) or not math.isfinite(duration) or duration <= 0:
        raise ValueError("Duration must be positive")
    if abs(duration * 1000 - round(duration * 1000)) > 1e-6:
        raise ValueError("Duration must be representable in milliseconds")
    def encode(value):
        return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)
    return [
        {"role": "system", "content": render_prompt(PURPOSE, "system")},
        {"role": "user", "content": render_prompt(
            PURPOSE, "user", BEAT_NUMBER=str(beat_number), BEAT=beat, DURATION=f"{duration:g}",
            VISUAL_STYLE=visual_style, MUSIC="Disabled" if no_music else "Allowed if appropriate",
            CHARACTERS=encode(characters), OPENING_STATE=encode(opening_state),
            ENVIRONMENT=encode(environment), REFERENCES=encode(references))},
    ]


def parse_result(raw, duration, references, *, no_music=False):
    if isinstance(raw, str):
        raw = json.loads(raw, object_pairs_hook=_unique_object)
    if not isinstance(raw, dict) or set(raw) != set(FIELDS):
        raise ValueError(f"Expected exactly {', '.join(FIELDS)}")
    result = {}
    for field in FIELDS:
        value = raw[field]
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field} must be nonempty text")
        result[field] = value.strip()
    detail = result["detailed_description"]
    if not re.match(r"^\[Shot 1\]\s+\S", detail):
        raise ValueError("detailed_description must open with [Shot 1] and a composition")
    times = []
    for line in detail.splitlines():
        if line.lstrip().startswith("At "):
            if not _TIME.fullmatch(line):
                raise ValueError(f"Invalid timed action: {line}")
    for match in _TIME.finditer(detail):
        mins, secs, millis = map(int, match.groups()[:3])
        if secs >= 60:
            raise ValueError("Timestamp seconds must be below 60")
        times.append((mins * 60 + secs) * 1000 + millis)
    if not times or any(a >= b for a, b in zip(times, times[1:])):
        raise ValueError("Timed actions must be strictly increasing")
    if times[-1] != round(duration * 1000):
        raise ValueError(f"Final timestamp must equal {duration:g} seconds")
    supplied = references if isinstance(references, str) else json.dumps(references)
    allowed = {tag.casefold() for tag in _TAG.findall(supplied)}
    used = {tag.casefold() for value in result.values() for tag in _TAG.findall(value)}
    if used - allowed:
        raise ValueError("Unbound reference identifiers: " + ", ".join(sorted(used - allowed)))
    if no_music and result["non_diegetic_music"].rstrip(".").casefold() != "none":
        raise ValueError("Music was disabled")
    return result


def format_h3(result):
    return "\n\n".join(f"{field}:\n{result[field]}" for field in FIELDS) + "\n"


def direct(beat, duration, characters, opening_state, environment, references,
           *, llm_request, beat_number=1, visual_style="Live-action cinematic",
           no_music=False, history_metadata=None):
    """One creative call; Python validates and assembles the five H3 sections."""
    try:
        messages = build_messages(beat, duration, characters, opening_state, environment, references,
                                  beat_number=beat_number, visual_style=visual_style, no_music=no_music)
        raw = llm_request(messages, response_format=None, parse_json_response=False,
                          single_content_attempt=True, max_retries=1, complete_prompt=True,
                          history_metadata={**(history_metadata or {}), "purpose": PURPOSE, "beat": beat_number})
        return parse_result(raw, duration, references, no_music=no_music)
    except Exception as error:
        raise DirectorH3Error(f"D1 failed: {error}") from error


def main():
    import argparse
    import sys
    from contextlib import redirect_stdout
    with redirect_stdout(sys.stderr):
        import minimax
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--beat", type=int, default=1)
    parser.add_argument("--duration", type=float, required=True)
    parser.add_argument("--beats", default=minimax.BEATS_FILE)
    parser.add_argument("--characters", default=minimax.CHARACTER_CANON_FILE)
    parser.add_argument("--environment", default=minimax.ENVIRONMENT_CANON_FILE)
    parser.add_argument("--subjects", default=minimax.SUBJECT_DEFINITIONS_FILE)
    parser.add_argument("--references", help="Additional already-assigned H3 reference bindings (text file)")
    parser.add_argument("--opening-state", help="Committed opening WorldState JSON; required for later beats")
    parser.add_argument("--visual-style", default=minimax.DEFAULT_VISUAL_STYLE)
    parser.add_argument("--no-music", action="store_true")
    parser.add_argument("--output", help="Execute once and save H3 text; omit for request preview")
    args = parser.parse_args()
    beats = minimax.load_beats(args.beats)
    if not 1 <= args.beat <= len(beats):
        parser.error("Beat number is out of range")
    if args.beat > 1 and not args.opening_state:
        parser.error("Later beats require --opening-state")
    chars = json.loads(Path(args.characters).read_text(encoding="utf-8"))
    env = json.loads(Path(args.environment).read_text(encoding="utf-8"))
    opening = json.loads(Path(args.opening_state).read_text(encoding="utf-8")) if args.opening_state else chars["opening_presence"]
    references = minimax.load_text_file(args.subjects, required=False)
    if args.references:
        references += "\n" + Path(args.references).read_text(encoding="utf-8")
    inputs = (beats[args.beat - 1], args.duration, chars["characters"], opening, env["setting_description"], references)
    options = dict(beat_number=args.beat, visual_style=minimax.normalize_visual_style(args.visual_style),
                   no_music=args.no_music)
    if not args.output:
        print(json.dumps(build_messages(*inputs, **options), ensure_ascii=False, indent=2))
        return
    with redirect_stdout(sys.stderr):
        result = direct(*inputs, llm_request=minimax.ask_llm, **options)
    output = format_h3(result)
    _atomic_text(args.output, output)
    print(output, end="")


if __name__ == "__main__":
    main()
