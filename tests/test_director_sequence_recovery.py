"""D3 retry and resume preserve the D1 candidate and accepted prefix."""
import json
from unittest.mock import Mock

import pytest

import director_sequence as seq
from tests.test_director_h3 import response
from tests.test_director_h3_validation import VALID, REJECT, CAST, ENV


def run(root, model, callback=None):
    return seq.run(["Amy stands.", "Amy lines up mugs."], CAST, ENV, "", 8, root,
                   llm_request=model, visual_style="cinematic", no_music=True,
                   on_accepted=callback)


def purposes(model):
    return [call.kwargs["history_metadata"]["purpose"] for call in model.call_args_list]


@pytest.mark.parametrize("legacy", [False, True])
def test_exhausted_d3_resumes_same_candidate_and_keeps_accepted_prefix(tmp_path, legacy):
    model = Mock(side_effect=[response(), VALID, response(), {"valid": "yes"}, "invalid", {"valid": 1}])
    callback = Mock()
    with pytest.raises(RuntimeError, match="Beat 2: D3 verdict unavailable"):
        run(tmp_path, model, callback)
    assert purposes(model) == ["director_h3", "director_h3_validation", "director_h3",
                              "director_h3_validation", "director_h3_validation", "director_h3_validation"]
    assert seq.load(tmp_path/"checkpoint.json")["completed"] == 1
    callback.assert_called_once_with(1)
    candidate = (tmp_path/"beat_002_attempt_1_h3.txt").read_text()
    original = (tmp_path/"beat_001_h3.txt").read_bytes()
    assert len(list((tmp_path/"d3_rejections").rglob("attempt-*.json"))) == 3
    assert not (tmp_path/"beat_002_validation.json").exists()
    if legacy:
        (tmp_path/"beat_002_pending_d3.json").unlink()
    model.reset_mock()
    model.side_effect = [VALID]
    run(tmp_path, model)
    assert purposes(model) == ["director_h3_validation"]
    assert candidate in model.call_args.args[0][1]["content"]
    assert (tmp_path/"beat_002_h3.txt").read_text() == candidate
    assert (tmp_path/"beat_001_h3.txt").read_bytes() == original
    assert seq.load(tmp_path/"checkpoint.json")["completed"] == 2
    assert not (tmp_path/"beat_002_pending_d3.json").exists()


@pytest.mark.parametrize("issue_type", ["beat_execution", "opening_state_conflict"])
def test_valid_negative_verdict_regenerates_d1_only_after_d3_correction(tmp_path, issue_type):
    """<summary>Retry a rejected beat using the validator's correction.</summary>"""
    rejection = {**REJECT, "issues": [{**REJECT["issues"][0], "type": issue_type}]}
    model = Mock(side_effect=[response(), {"valid": "false"}, rejection,
                              response(), VALID, response(), VALID])
    run(tmp_path, model)
    assert purposes(model) == ["director_h3", "director_h3_validation", "director_h3_validation",
                               "director_h3", "director_h3_validation", "director_h3", "director_h3_validation"]
    assert REJECT["issues"][0]["correction"] in model.call_args_list[3].args[0][1]["content"]


@pytest.mark.parametrize("outcome", ["accepted", "rollback_recommended", "retry_failed"])
def test_exhausted_drafts_get_one_recovery_recommendation(tmp_path, outcome):
    """<summary>Diagnose exhaustion and preserve accepted beats when recovery pauses.</summary>"""
    advice = {"action": "rollback" if outcome == "rollback_recommended" else "retry",
              "diagnosis": "The required count and staged taps disagree.",
              "correction": "Stage exactly three taps and count each one."}
    retries = [] if advice["action"] == "rollback" else [response(), VALID if outcome == "accepted" else REJECT]
    model = Mock(side_effect=[response(), VALID, *([response(), REJECT] * 3), advice, *retries])
    accepted = {}

    def checkpoint(number):
        """<summary>Capture the accepted prefix before recovery begins.</summary>"""
        if number == 1:
            for path in tmp_path.glob("beat_001*"):
                accepted[path] = path.read_bytes()

    result = run(tmp_path, model, checkpoint)
    assert (result is not None) == (outcome == "accepted")
    recovery = seq.load(tmp_path/"beat_002_recovery.json")
    assert recovery["status"] == outcome
    assert len(recovery["failures"]) == 3
    assert purposes(model).count("director_h3_recovery") == 1
    assert purposes(model).count("director_h3") == (4 if advice["action"] == "rollback" else 5)
    assert all(path.read_bytes() == before for path, before in accepted.items())
    assert seq.load(tmp_path/"checkpoint.json")["completed"] == (2 if outcome == "accepted" else 1)
    if retries:
        assert advice["correction"] in model.call_args_list[-2].args[0][1]["content"]


def test_changed_pending_candidate_fails_closed(tmp_path):
    model = Mock(side_effect=[response(), RuntimeError("offline")])
    with pytest.raises(RuntimeError, match="D3 verdict unavailable"):
        run(tmp_path, model)
    (tmp_path/"beat_001_attempt_1_h3.txt").write_text("changed")
    model.reset_mock()
    with pytest.raises(ValueError, match="Pending D3 candidate changed"):
        run(tmp_path, model)
    model.assert_not_called()
