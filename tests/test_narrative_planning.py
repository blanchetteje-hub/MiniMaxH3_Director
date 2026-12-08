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


def project(tmp_path, request, **kwargs):
    return minimax.load_or_generate_beats(
        str(tmp_path / "beats.txt"), STORY, 3, llm_request=request,
        story_duration_seconds=24, story_arc_path=str(tmp_path / "arc.json"),
        expanded_story_path=str(tmp_path / "expanded_story.txt"), **kwargs,
    )


def purposes(request):
    return [call.kwargs["history_metadata"]["purpose"] for call in request.call_args_list]


def test_pipeline_has_two_calls_and_reuses_accepted_plan(tmp_path):
    request = Mock(side_effect=[{"story": EXPANDED}, BEATS])
    with patch.object(minimax, "_run_forward_beat_validation", side_effect=AssertionError("legacy audit")):
        assert project(tmp_path, request) == TEXTS
        assert purposes(request) == ["story_expansion", "story_to_beats"]
        assert project(tmp_path, request) == TEXTS
        assert request.call_count == 2
    assert (tmp_path / "expanded_story.txt").read_text().strip() == EXPANDED
    arc = minimax.load_story_arc(str(tmp_path / "arc.json"), 3, STORY)
    assert [row["event"] for row in arc["phases"][0]["required_events"]] == TEXTS
    assert not (tmp_path / "beat_validation_state.json").exists()


def test_p2_failure_keeps_accepted_p1_and_does_not_retry(tmp_path):
    request = Mock(side_effect=[{"story": EXPANDED}, {"beats": []}])
    with pytest.raises(p.PlanningError, match="Beat creation"):
        project(tmp_path, request)
    assert purposes(request) == ["story_expansion", "story_to_beats"]
    assert (tmp_path / "expanded_story.txt").read_text().strip() == EXPANDED
    assert not (tmp_path / "beats.txt").exists()
    second = Mock(return_value=BEATS)
    assert project(tmp_path, second) == TEXTS
    assert purposes(second) == ["story_to_beats"]
    assert EXPANDED in second.call_args.args[0][1]["content"]


def test_p1_failure_stops_before_p2(tmp_path):
    request = Mock(return_value="not JSON")
    with pytest.raises(p.PlanningError, match="Story expansion"):
        project(tmp_path, request)
    assert purposes(request) == ["story_expansion"]
    assert not (tmp_path / "expanded_story.txt").exists()


def test_explicit_bypass_and_authored_context(tmp_path):
    request = Mock(return_value=BEATS)
    assert project(tmp_path, request, skip_story_expansion=True,
        subject_information="Mara", canonical_data="Mara wears a red coat.",
        beat_instructions="Preserve the gate.", phrase_exclusions=["teleport"]) == TEXTS
    assert purposes(request) == ["story_to_beats"]
    user = request.call_args.args[0][1]["content"]
    assert "Mara wears a red coat." in user
    assert "Preserve the gate." in user
    assert "teleport" in user
    assert (tmp_path / "expanded_story.txt").read_text().strip() == STORY


def test_p2_preserves_existing_accepted_plan_when_explicit_regeneration_fails(tmp_path):
    request = Mock(side_effect=[{"story": EXPANDED}, BEATS])
    project(tmp_path, request)
    before = (tmp_path / "beats.txt").read_bytes()
    with pytest.raises(p.PlanningError):
        project(tmp_path, Mock(return_value={"beats": []}), force_generate=True)
    assert (tmp_path / "beats.txt").read_bytes() == before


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


def test_transport_uses_exact_p1_template_and_raw_json(tmp_path):
    response = Mock(status_code=200, text="")
    response.json.return_value = {"choices": [{"message": {"content": json.dumps({"story": EXPANDED})}, "finish_reason": "stop"}]}
    with patch.object(minimax.requests, "post", return_value=response) as post, patch.object(minimax, "append_prompt_history") as history:
        assert p.expand_story(STORY, 24, 3, llm_request=minimax.ask_llm,
                              path=tmp_path / "expanded.txt") == EXPANDED
        post.assert_called_once()
        assert post.call_args.kwargs["json"]["messages"] == p.build_expansion_messages(STORY, 24, 3)
        assert "response_format" not in post.call_args.kwargs["json"]
        assert history.call_args_list[-1].kwargs["metadata"]["entry_type"] == "response"


def test_planning_error_stops_supervisor():
    with patch.object(minimax, "reset_console_logs"), patch.object(minimax, "clear_state_media_output"), patch.object(minimax, "_run_main", side_effect=p.PlanningError("P2 invalid")) as run:
        with pytest.raises(p.PlanningError, match="P2 invalid"):
            minimax.main()
        run.assert_called_once()


def test_explicit_bypass_flag():
    args = minimax.parse_args(["--generate-beats", "3", "8", "--skip-story-expansion"])
    assert args.skip_story_expansion


def test_planning_mode_runs_p1_p2_p4_in_order(tmp_path):
    source = tmp_path / "story.txt"
    source.write_text(STORY, encoding="utf-8")
    args = minimax.parse_args(["--generate-beats", "3", "8"])
    response = {"characters": [{
        "name": "Mara", "age": 32, "gender": "female", "clothing": "Red coat",
        "other_facts": [{"field": "hair_color", "value": "black"}], "status": "present", "initial_state": "At the gate",
        "reason": "The first action starts there."
    }]}
    request = Mock(side_effect=[{"story": EXPANDED}, BEATS, response])
    with patch.multiple(minimax,
        STORY_FILE=str(source), BEATS_FILE=str(tmp_path / "beats.txt"),
        EXPANDED_STORY_FILE=str(tmp_path / "expanded_story.txt"),
        STORY_ARC_FILE=str(tmp_path / "story_arc.json"),
        CHARACTER_CANON_FILE=str(tmp_path / "character_canon.json"),
        SUBJECT_DEFINITIONS_FILE=str(tmp_path / "subjects.txt"),
        CANONICAL_DATA_FILE=str(tmp_path / "canonical_data.txt"),
        PHRASE_EXCLUSIONS_FILE=str(tmp_path / "phrase_exclusions.txt"),
    ), patch.object(minimax, "parse_args", return_value=args), \
        patch.object(minimax, "reset_prompt_history"), \
        patch.object(minimax, "ask_llm", request), \
        patch.object(minimax, "validate_runtime_environment") as runtime:
        assert minimax._run_main(Mock()) is None
        runtime.assert_not_called()
    assert purposes(request) == ["story_expansion", "story_to_beats", "character_initialization"]
    assert EXPANDED in request.call_args_list[-1].args[0][1]["content"]
    assert json.loads((tmp_path / "character_canon.json").read_text())["characters"][0]["name"] == "Mara"


def test_changed_canonical_inputs_invalidate_planning_artifacts(tmp_path):
    request = Mock(side_effect=[{"story": EXPANDED}, BEATS, {"story": EXPANDED}, BEATS])
    project(tmp_path, request, canonical_data="Mara wears a coat.")
    project(tmp_path, request, canonical_data="Mara wears a vest.")
    assert purposes(request) == ["story_expansion", "story_to_beats", "story_expansion", "story_to_beats"]


def test_phrase_exclusion_fails_once_without_beat_artifact(tmp_path):
    request = Mock(side_effect=[{"story": EXPANDED}, BEATS])
    with pytest.raises(p.PlanningError, match="prohibited"):
        project(tmp_path, request, phrase_exclusions=["bridge"])
    assert purposes(request) == ["story_expansion", "story_to_beats"]
    assert not (tmp_path / "beats.txt").exists()
