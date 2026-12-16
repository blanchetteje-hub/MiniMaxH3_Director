"""D1: a single complete H3 prompt request, independently testable."""
import json
import math
from pathlib import Path
import re

from narrative_planning import PlanningError, _atomic_text
from llm_json import decode
from prompt_loader import render_prompt

PURPOSE = "director_h3"
FIELDS = ("subject_definitions", "retention_analysis", "detailed_description",
          "overall_soundscape", "non_diegetic_music")
MODEL_FIELDS = FIELDS[1:]
_TIME = re.compile(
    r"^[ \t]*At[ \t]+(\d{2,}):(\d{2})\.(\d{3})[ \t]+seconds\b"
    r"(?:[ \t]*[,;:][ \t]*|[ \t]+)(\S[^\n]*)$", re.I
)
_TIME_START = re.compile(r"^[ \t]*At[ \t]+", re.I)
_TAG = re.compile(r"<(?:Subject|Picture|Video)\s+\d+>", re.I)


class DirectorH3Error(PlanningError):
    """A rejected D1 result; do not substitute another creative operation."""


def build_messages(beat, duration, characters, opening_state, environment, references,
                   *, beat_number=1, visual_style="Live-action cinematic", no_music=False, feedback=""):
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
            ENVIRONMENT=encode(environment), REFERENCES=encode(references), FEEDBACK=feedback or "None.")},
    ]


def parse_result(raw, duration, references, *, no_music=False):
    if isinstance(raw, str):
        raw = decode(raw, stage="D1")
    if not isinstance(raw, dict) or set(raw) != set(MODEL_FIELDS):
        raise ValueError(f"Expected exactly {', '.join(MODEL_FIELDS)}")
    result = {}
    for field in MODEL_FIELDS:
        value = raw[field]
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field} must be nonempty text")
        result[field] = value.strip()
    detail = result["detailed_description"]
    if not re.match(r"^\[Shot 1\]\s+\S", detail):
        raise ValueError("detailed_description must open with [Shot 1] and a composition")
    times = []
    normalized = []
    for line in detail.splitlines():
        if not _TIME_START.match(line):
            normalized.append(line)
            continue
        match = _TIME.fullmatch(line)
        if not match:
            raise ValueError(f"Invalid timed action: {line}")
        mins, secs, millis = map(int, match.groups()[:3])
        if secs >= 60:
            raise ValueError("Timestamp seconds must be below 60")
        action = match.group(4).strip()
        if not action or not any(char.isalnum() for char in action):
            raise ValueError(f"Missing timed action: {line}")
        times.append((mins * 60 + secs) * 1000 + millis)
        # Normalize syntax only; never rewrite the time or creative action.
        normalized.append(f"At {mins:02d}:{secs:02d}.{millis:03d} seconds, {action}")
    result["detailed_description"] = "\n".join(normalized)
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


def _h3_visual_identity_text(detailed_description):
    """Mask dialogue/addressee text before resolving visual Subjects."""
    source = str(detailed_description or "")
    masked = list(source)

    def blank(start, end):
        for index in range(max(0, start), min(len(masked), end)):
            if masked[index] not in "\n":
                masked[index] = " "

    for match in re.finditer(r"<d>.*?</d>", source, flags=re.IGNORECASE | re.DOTALL):
        blank(match.start(), match.end())

    quote_pattern = re.compile(
        r'"[^"\r\n]+"|\u201c[^\u201d\r\n]+\u201d|\u2018[^\u2019\r\n]+\u2019'
    )
    quote_matches = list(quote_pattern.finditer(source))
    for match in quote_matches:
        blank(match.start(), match.end())

    speech_pattern = re.compile(
        r"(?i)\b(?:says?|said|asks?|answers?|replies|shouts?|whispers?|yells?|"
        r"tells?|exclaims?|narrates?|calls?(?:\s+out)?|cries?|murmurs?|"
        r"mutters?|growls?|screams?)\b"
    )
    masked_text = "".join(masked)
    for speech in speech_pattern.finditer(masked_text):
        quote = next(
            (candidate for candidate in quote_matches if candidate.start() >= speech.end()),
            None,
        )
        if quote is None:
            continue
        clause = masked_text[speech.end():quote.start()]
        to_match = re.search(r"(?i)\bto\b", clause)
        if to_match is not None and "\n" not in clause:
            blank(speech.end() + to_match.start(), quote.start())

    return "".join(masked)

def _h3_visual_subject_ids(detailed_description, registry):
    visual = _h3_visual_identity_text(detailed_description)
    visible = {int(n) for n in re.findall(r"(?i)<Subject\\s+(\\d+)>", visual)}
    for sid, record in registry.items():
        name = record["name"]
        if re.search(rf"(?i)(?<!\\w){re.escape(name)}(?!\\w)", visual):
            visible.add(sid)
    return visible


def format_canonical_character_sentence(record):
    """Project P4's canonical fields into D1 subject text without inference."""
    name = record["name"]
    age = record.get("age")
    gender = record.get("gender")
    clothing = str(record.get("clothing") or "").strip().rstrip(".")
    facts = []
    if type(age) is int:
        facts.append(f"{age} years old")
    if gender:
        facts.append(str(gender))
    if clothing:
        facts.append(f"clothing: {clothing}")
    return f"{name}: {'; '.join(facts)}." if facts else ""


def build_subject_definitions(characters, references, detailed_description, *, reference_text=""):
    """Project visible Subjects and P4 facts; never let D1 invent bindings."""
    from minimax import parse_subject_registry

    if not isinstance(references, str):
        raise ValueError("Reference bindings must be supplied as H3 definition text")
    registry = parse_subject_registry(references)
    visible = _h3_visual_subject_ids(detailed_description, registry)
    visual = _h3_visual_identity_text(detailed_description)
    known_names = {row["name"].casefold() for row in registry.values()}
    picture_owners = {}
    for sid, row in registry.items():
        for picture in row.get("picture_ids", []):
            picture_owners.setdefault(picture, set()).add(sid)

    # Explicit media references are binding requirements, not assertions of
    # on-screen presence. Preserve their owners even when the visual prose
    # uses only a Picture tag, pronoun, or a reference in another H3 section.
    used = detailed_description + "\n" + reference_text
    visible.update(int(n) for n in re.findall(r"(?i)<Subject\s+(\d+)>", used))
    for number in {int(n) for n in re.findall(r"(?i)<Picture\s+(\d+)>", used)}:
        owners = picture_owners.get(number, set())
        if len(owners) > 1:
            raise ValueError(f"Picture {number} has ambiguous Subject ownership")
        visible.update(owners)

    lines = []
    for line in references.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        subject = re.match(r"(?i)^<Subject\s+(\d+)>", line)
        if subject:
            sid = int(subject[1])
            if sid not in registry:
                raise ValueError(f"Unparseable Subject binding: {line}")
            if sid in visible:
                lines.append(line)
            continue
        # Non-character media bindings (environment, first/last frame, etc.)
        # remain intact. Character image clauses follow their owning subject.
        picture = re.match(r"(?i)^<Picture\s+(\d+)>", line)
        owners = picture_owners.get(int(picture[1]), set()) if picture else set()
        if not owners or owners & visible:
            lines.append(line)

    # Allocate text-only Subject IDs from the entire canon, not the current
    # visible subset, so their numbers are stable across independent beats.
    # Do not allocate a Picture or Video ID for a character without a binding.
    next_id = max(registry, default=0) + 1
    for record in characters:
        name = str(record.get("name", "")).strip()
        if not name or name.casefold() in known_names:
            continue
        sid = next_id
        next_id += 1
        if not re.search(rf"(?i)(?<!\w){re.escape(name)}(?!\w)", visual):
            continue
        sentence = format_canonical_character_sentence(record)
        definition = f"<Subject {sid}> is {name}."
        if sentence:
            definition += " " + sentence
        facts = [f"{key.replace('_', ' ')}: {value}" for key, value in record.items()
                 if key not in {"name", "age", "gender", "clothing"}
                 and isinstance(value, str) and value.strip()]
        if facts:
            definition += " " + "; ".join(facts).rstrip(".") + "."
        lines.append(definition)
    return "\n".join(lines) or "N/A"


def format_h3(result):
    return "\n\n".join(f"{field}:\n{result[field]}" for field in FIELDS) + "\n"


def direct(beat, duration, characters, opening_state, environment, references,
           *, llm_request, beat_number=1, visual_style="Live-action cinematic",
           no_music=False, history_metadata=None, feedback=""):
    """One creative call; Python validates and assembles the five H3 sections."""
    try:
        messages = build_messages(beat, duration, characters, opening_state, environment, references,
                                  beat_number=beat_number, visual_style=visual_style, no_music=no_music, feedback=feedback)
        raw = llm_request(messages, response_format=None, parse_json_response=False,
                          single_content_attempt=True, max_retries=1, complete_prompt=True,
                          history_metadata={**(history_metadata or {}), "purpose": PURPOSE, "beat": beat_number})
        result = parse_result(raw, duration, references, no_music=no_music)
        subject_text = build_subject_definitions(
            characters, references, result["detailed_description"],
            reference_text="\n".join(result[field] for field in MODEL_FIELDS if field != "detailed_description"))
        # Enforce the same binding invariant as G2 before D3 can accept the beat.
        from minimax import parse_subject_registry
        projected = parse_subject_registry(subject_text)
        bound = {number for row in projected.values() for number in row.get("picture_ids", [])}
        bound.update(int(n) for n in re.findall(r"(?im)^\s*<Picture\s+(\d+)>", subject_text))
        used = {int(n) for n in re.findall(r"(?i)<Picture\s+(\d+)>", "\n".join([subject_text, *result.values()]))}
        if used - bound:
            raise ValueError(f"Unbound authored Picture tags: {sorted(used - bound)}")
        return {"subject_definitions": subject_text, **result}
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
    from character_initialization import reference_definitions
    references = reference_definitions(chars, references)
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
