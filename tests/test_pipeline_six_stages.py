"""Exercise the real orchestration with deterministic six-stage LLM replies."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import minimax
import pipeline
from tests.test_character_initialization import character
from tests.test_director_h3 import response
from tests.test_environment_initialization import fixture


def test_six_stage_pipeline_and_resume(tmp_path, monkeypatch):
    beat = "Amy stands behind the counter and lines up clay mugs."
    replies = [
        beat,
        {"beats": [{"beat_number": 1, "beat_text": beat}]},
        {"characters": [character("Amy")]},
        fixture(),
        response(),
        {"valid": True, "issues": [], "continuity": {}},
    ]
    model = Mock(side_effect=[reply if isinstance(reply, str) else json.dumps(reply) for reply in replies])
    monkeypatch.setattr(minimax, "ask_llm", model)
    identity = dict(duration=8, count=1, megapixels=0.2, story=beat,
                    instructions="", subjects="", canon="", exclusions=[],
                    style="cinematic", loras=[], authored={}, existing_beats=None,
                    steps=6, seed=42, bypass=False, no_music=True)
    args = SimpleNamespace(beats_only=False, prompts_only=True)
    assert pipeline.execute_run(args, minimax, tmp_path, identity, None) == tmp_path
    assert [call.kwargs["history_metadata"]["purpose"] for call in model.call_args_list] == [
        "story_expansion", "story_to_beats", "character_initialization",
        "environment_architect", "director_h3", "director_h3_validation",
    ]
    assert (tmp_path / "director" / "beat_001_h3.txt").is_file()
    assert json.loads((tmp_path / "director" / "checkpoint.json").read_text())["completed"] == 1
    model.reset_mock()
    model.side_effect = AssertionError("Accepted checkpoint should not call the model")
    assert pipeline.execute_run(args, minimax, tmp_path, identity, None) == tmp_path
    model.assert_not_called()


def test_p2_exhaustion_restarts_p1_until_success(tmp_path, monkeypatch):
    beat = "Amy stands behind the counter and lines up clay mugs."
    revised = "Amy arranges clay mugs behind the counter."
    invalid = json.dumps({"beats": []})
    valid = json.dumps({"beats": [{"beat_number": 1, "beat_text": revised}]})
    model = Mock(side_effect=[beat, invalid, invalid, invalid,
                              revised, invalid, invalid, invalid, revised, valid])
    monkeypatch.setattr(minimax, "ask_llm", model)
    monkeypatch.setattr(minimax, "BEATS_FILE", str(tmp_path / "export.txt"))
    identity = dict(duration=8, count=1, megapixels=0.2, story=beat,
                    instructions="", subjects="", canon="", exclusions=[],
                    style="cinematic", loras=[], authored={}, existing_beats=None,
                    steps=4, seed=42, bypass=False, no_music=True)
    args = SimpleNamespace(beats_only=True, prompts_only=False)
    assert pipeline.execute_run(args, minimax, tmp_path, identity, None) == tmp_path
    assert [call.kwargs["history_metadata"]["purpose"] for call in model.call_args_list] == (
        ["story_expansion", "story_to_beats", "story_to_beats", "story_to_beats"] * 2
        + ["story_expansion", "story_to_beats"])
    assert (tmp_path / "expanded_story.txt").read_text().strip() == revised
    assert (tmp_path / "export.txt").read_text().strip() == revised
    assert len(list((tmp_path / "p2_rejections").glob("*/attempt-*.json"))) == 6
