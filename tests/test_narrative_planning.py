"""P1/P2 stage, transport and cache tests without a running LLM or ComfyUI."""
import json
from pathlib import Path
from unittest.mock import Mock, patch
import pytest

import minimax
import narrative_planning as p


STORY = "Mara opens a gate, crosses the bridge, and closes the gate."
EXPANDED = "Mara opens the iron gate. She crosses the wooden bridge and closes the gate."
TEXTS = ["Mara opens the iron gate.", "Mara crosses the bridge.", "Mara closes the gate."]
BEATS = {"beats": [{"beat_number": i, "beat_text": t} for i, t in enumerate(TEXTS, 1)]}


@pytest.mark.parametrize("invalid", [
    {"beats": []},
    {"beats": [{"beat_number": True, "beat_text": "The gate opens."}]},
    {"beats": [{"beat_number": 2, "beat_text": "The gate opens."}]},
    {"beats": [{"beat_number": 1, "beat_text": ""}]},
    {"beats": [{"beat_number": 1, "beat_text": "Two\nlines."}]},
    {"beats": [{"beat_number": 1, "beat_text": "A gate. --lora file:1"}]},
    {"beats": [{"beat_number": 1, "beat_text": "A gate.", "extra": "field"}]},
])
def test_invalid_beat_contract(invalid):
    with pytest.raises(ValueError):
        p.parse_beats(invalid, 1)


def test_transport_uses_exact_p1_template_and_raw_prose(tmp_path):
    response = Mock(status_code=200, text="")
    response.json.return_value = {"choices": [{"message": {"content": EXPANDED}, "finish_reason": "stop"}]}
    with patch.object(minimax.requests, "post", return_value=response) as post, patch.object(minimax, "append_prompt_history") as history:
        assert p.expand_story(STORY, 24, 3, llm_request=minimax.ask_llm,
                              path=tmp_path / "expanded.txt") == EXPANDED
        post.assert_called_once()
        assert post.call_args.kwargs["json"]["messages"] == p.build_expansion_messages(STORY, 24, 3)
        assert "response_format" not in post.call_args.kwargs["json"]
        assert history.call_args_list[-1].kwargs["metadata"]["entry_type"] == "response"



def test_planning_requests_are_stage_owned_and_single_attempt(tmp_path):
    model = Mock(side_effect=[EXPANDED, BEATS])
    expanded = p.expand_story(STORY, 24, 3, llm_request=model, path=tmp_path / "expanded.txt")
    messages = p.build_beats_messages(STORY, expanded, 24, 3)
    assert p.create_beats(messages, 3, llm_request=model) == TEXTS
    assert [call.kwargs["history_metadata"]["purpose"] for call in model.call_args_list] == ["story_expansion", "story_to_beats"]
    assert all(call.kwargs["complete_prompt"] and call.kwargs["max_retries"] == 1 for call in model.call_args_list)


def test_p2_corrects_count_and_retains_rejection(tmp_path):
    model = Mock(side_effect=[{"beats": BEATS["beats"][:2]}, BEATS])
    messages = p.build_beats_messages(STORY, EXPANDED, 24, 3)
    assert p.create_beats(messages, 3, llm_request=model, diagnostics_dir=tmp_path) == TEXTS
    assert model.call_count == 2
    correction = model.call_args.args[0]
    assert correction[:2] == messages
    assert "received 2" in correction[-1]["content"]
    report = json.loads(next(tmp_path.glob("*/attempt-1.json")).read_text())
    assert report["response"]["beats"] == BEATS["beats"][:2]


def test_p2_stops_after_three_rejections(tmp_path):
    model = Mock(return_value={"beats": []})
    with pytest.raises(p.PlanningError, match="after 3 attempts"):
        p.create_beats([], 3, llm_request=model, diagnostics_dir=tmp_path)
    assert model.call_count == 3
    assert len(list(tmp_path.glob("*/attempt-*.json"))) == 3


def test_p2_corrects_constraint_failure():
    model = Mock(return_value=BEATS)
    validate = Mock(side_effect=[["Missing authored action"], []])
    assert p.create_beats([], 3, llm_request=model, validate=validate) == TEXTS
    assert "Missing authored action" in model.call_args.args[0][-1]["content"]


def test_p2_transport_failure_is_not_semantic_retry():
    model = Mock(side_effect=RuntimeError("offline"))
    with pytest.raises(p.PlanningError, match="request failed"):
        p.create_beats([], 3, llm_request=model)
    model.assert_called_once()
