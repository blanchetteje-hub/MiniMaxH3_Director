"""P1 and P2: two independent single-inference planning operations."""

import hashlib
import json
import math
import os
from pathlib import Path
import tempfile

from prompt_loader import render_prompt


class PlanningError(RuntimeError):
    """A planning operation failed; requires explicit intervention, not backsteps."""


def _dimensions(duration, count):
    if type(count) is not int or count <= 0:
        raise ValueError("Clip count must be a positive integer")
    duration = float(duration)
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("Film duration must be positive")
    return duration


def build_expansion_messages(story, duration, count, *, subjects="", canonical_data="", beat_instructions=""):
    duration = _dimensions(duration, count)
    if not story.strip():
        raise ValueError("Authored story is empty")
    return [
        {"role": "system", "content": render_prompt("story_expansion", "system")},
        {"role": "user", "content": render_prompt(
            "story_expansion", "user", STORY=story, SUBJECTS=subjects, CANONICAL_DATA=canonical_data,
            DURATION=f"{duration:g}", COUNT=str(count), BEAT_INSTRUCTIONS=beat_instructions,
        )},
    ]


def build_beats_messages(story, expanded_story, duration, count, *, subjects="", canonical_data="",
                         beat_instructions="", phrase_exclusions=()):
    duration = _dimensions(duration, count)
    if not story.strip() or not expanded_story.strip():
        raise ValueError("Authored and accepted working stories are required")
    return [
        {"role": "system", "content": render_prompt("story_to_beats", "system")},
        {"role": "user", "content": render_prompt(
            "story_to_beats", "user", STORY=story, EXPANDED_STORY=expanded_story,
            SUBJECTS=subjects, CANONICAL_DATA=canonical_data, COUNT=str(count),
            DURATION=f"{duration:g}", CLIP_DURATION=f"{duration/count:g}",
            BEAT_INSTRUCTIONS=beat_instructions, PHRASE_EXCLUSIONS="\n".join(phrase_exclusions),
        )},
    ]


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def _object(raw, key):
    if isinstance(raw, str):
        raw = json.loads(raw, object_pairs_hook=_unique_object)
    if not isinstance(raw, dict) or set(raw) != {key}:
        raise ValueError(f"Expected exactly one JSON object with key {key!r}")
    return raw[key]


def parse_expansion(raw):
    story = _object(raw, "story")
    if not isinstance(story, str) or not story.strip():
        raise ValueError("story must be a non-empty string")
    return story.strip()


def parse_beats(raw, count):
    rows = _object(raw, "beats")
    if not isinstance(rows, list) or len(rows) != count:
        raise ValueError(f"Expected exactly {count} beats")
    result = []
    for number, row in enumerate(rows, 1):
        if not isinstance(row, dict) or set(row) != {"beat_number", "beat_text"}:
            raise ValueError(f"Beat {number} requires exactly beat_number and beat_text")
        if type(row["beat_number"]) is not int or row["beat_number"] != number:
            raise ValueError(f"Expected consecutive integer beat_number {number}")
        text = row["beat_text"]
        if not isinstance(text, str) or not text.strip() or len(text.splitlines()) != 1:
            raise ValueError(f"Beat {number} must be a non-empty single-line string")
        if "--lora" in text.casefold():
            raise ValueError(f"Beat {number} contains a runtime LoRA directive")
        result.append(text.strip())
    return result


def _request(messages, purpose, llm_request, metadata):
    return llm_request(
        messages, response_format=None, parse_json_response=False,
        single_content_attempt=True, max_retries=1, complete_prompt=True,
        history_metadata={**(metadata or {}), "purpose": purpose},
    )


def input_hash(messages, **options):
    return hashlib.sha256(json.dumps(
        {"version": 1, "messages": messages, "options": options},
        ensure_ascii=False, sort_keys=True,
    ).encode("utf-8")).hexdigest()


def checkpoint_path(path):
    return Path(str(path) + ".planning.json")


def _atomic_text(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                         dir=path.parent, delete=False) as handle:
            temp = Path(handle.name)
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def read_accepted(path, fingerprint):
    """Reuse only artifacts whose input and actual content match the saved hash."""
    try:
        saved = json.loads(checkpoint_path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    if saved.get("input_sha256") != fingerprint:
        return None
    try:
        contents = Path(path).read_bytes()
    except FileNotFoundError:
        return None
    if hashlib.sha256(contents).hexdigest() != saved.get("output_sha256"):
        raise ValueError(f"Accepted artifact {path} has changed; use an explicit new run or existing mode")
    return contents.decode("utf-8")


def save_checkpoint(path, fingerprint):
    digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    _atomic_text(checkpoint_path(path), json.dumps(
        {"input_sha256": fingerprint, "output_sha256": digest}, indent=2) + "\n")


def expand_story(story, duration, count, *, llm_request, path, subjects="", canonical_data="",
                 beat_instructions="", bypass=False, history_metadata=None):
    """P1: persist accepted prose, independent of any subsequent P2 failure."""
    try:
        messages = build_expansion_messages(story, duration, count, subjects=subjects,
            canonical_data=canonical_data, beat_instructions=beat_instructions)
        fingerprint = input_hash(messages, bypass=bypass)
        accepted = read_accepted(path, fingerprint)
        if accepted is not None:
            return parse_expansion({"story": accepted})
        expanded = story.strip() if bypass else parse_expansion(
            _request(messages, "story_expansion", llm_request, history_metadata))
        _atomic_text(path, expanded + "\n")
        save_checkpoint(path, fingerprint)
        return expanded
    except Exception as error:
        raise PlanningError(f"Story expansion (P1) failed: {error}") from error


def create_beats(messages, count, *, llm_request, history_metadata=None):
    """P2: one exact-schema call; no audit, repair or predecessor regeneration."""
    try:
        return parse_beats(_request(messages, "story_to_beats", llm_request, history_metadata), count)
    except Exception as error:
        raise PlanningError(f"Beat creation (P2) failed: {error}") from error


def main():
    """Preview or execute a single planning operation using project input files."""
    import argparse
    import sys
    from contextlib import redirect_stdout

    with redirect_stdout(sys.stderr):
        import minimax

    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument("stage", choices=("p1", "p2"))
    parser.add_argument("--count", type=int, required=True)
    parser.add_argument("--clip-seconds", type=float, required=True)
    parser.add_argument("--story", default=minimax.STORY_FILE)
    parser.add_argument("--expanded-story", default=minimax.EXPANDED_STORY_FILE)
    parser.add_argument("--subjects", default=minimax.SUBJECT_DEFINITIONS_FILE)
    parser.add_argument("--canonical-data", default=minimax.CANONICAL_DATA_FILE)
    parser.add_argument("--phrase-exclusions", default=minimax.PHRASE_EXCLUSIONS_FILE)
    parser.add_argument("--output", help="Execute once and save to this path. Omit to preview the exact messages.")
    args = parser.parse_args()
    story, instructions = minimax.parse_story_beat_instructions(minimax.load_text_file(args.story))
    context = {
        "subjects": minimax.load_text_file(args.subjects, required=False),
        "canonical_data": minimax.load_text_file(args.canonical_data, required=False),
        "beat_instructions": instructions,
    }
    duration = args.count * args.clip_seconds
    if args.stage == "p1":
        messages = build_expansion_messages(story, duration, args.count, **context)
        if args.output:
            with redirect_stdout(sys.stderr):
                story = expand_story(story, duration, args.count, llm_request=minimax.ask_llm,
                                     path=args.output, **context)
            print(json.dumps({"story": story}, indent=2, ensure_ascii=False))
            return
    else:
        expanded = minimax.load_text_file(args.expanded_story)
        exclusions = minimax.load_phrase_exclusions(args.phrase_exclusions)
        messages = build_beats_messages(story, expanded, duration, args.count,
                                        phrase_exclusions=exclusions, **context)
        if args.output:
            with redirect_stdout(sys.stderr):
                beats = create_beats(messages, args.count, llm_request=minimax.ask_llm)
            issues = minimax.validate_generated_beat_instructions(beats, instructions)
            issues += minimax.validate_generated_beat_exclusions(beats, exclusions)
            if issues:
                raise PlanningError("; ".join(issues))
            result = {"beats": [{"beat_number": number, "beat_text": text}
                                for number, text in enumerate(beats, 1)]}
            serialized = json.dumps(result, indent=2, ensure_ascii=False)
            _atomic_text(args.output, serialized + "\n")
            print(serialized)
            return
    print(json.dumps(messages, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
