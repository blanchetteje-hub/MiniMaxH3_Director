"""D3 owns cinematic verdicts and advisory continuity, not physical actions."""
import copy
import json
from unittest.mock import Mock

import pytest
import director_h3_validation as d3

CAST = {"characters": [{"name": "Amy"}, {"name": "Guest"}], "opening_presence": [
    {"name": "Amy", "status": "present", "initial_state": "Behind the bar."},
    {"name": "Guest", "status": "absent", "initial_state": ""},
]}
ENV = {"starting_location": "Tavern", "setting_description": "A tavern."}
CANDIDATE = "[Shot 1] Amy stands."
VALID = {"valid": True, "issues": [], "continuity": {}}
REJECT = {"valid": False, "issues": [{"type": "beat_execution", "evidence": "Missing dialogue",
                                      "correction": "Include the dialogue"}], "continuity": {}}

def validate(response):
    state = d3.seed_calibration_state(CAST, ENV)
    before = copy.deepcopy(state)
    model = Mock(return_value=json.dumps(response))
    result = d3.validate("Amy stands.", "Guest enters.", CAST["characters"], "", state,
                         ENV["setting_description"], CANDIDATE, llm_request=model)
    model.assert_called_once()
    assert model.call_args.kwargs["history_metadata"]["purpose"] == d3.PURPOSE
    assert model.call_args.kwargs["max_retries"] == 1
    assert CANDIDATE in model.call_args.args[0][1]["content"]
    assert state == before
    return state, result

def test_seed_copies_explicit_facts():
    state = d3.seed_calibration_state(CAST, ENV)
    assert state["characters"]["Amy"] == {"presence": "present", "location": "Tavern", "opening_description": "Behind the bar."}
    assert state["characters"]["Guest"] == {"presence": "absent"}

def test_accepted_continuity():
    state, result = validate({**VALID, "continuity": {"characters": {"Guest": {"presence": "present", "location": "Tavern"}}}})
    assert result["valid"]
    assert result["closing_state"]["characters"]["Guest"]["presence"] == "present"
    assert result["closing_state"]["characters"]["Amy"] == state["characters"]["Amy"]

def test_rejection_never_commits_continuity():
    state, result = validate({**REJECT, "continuity": {"characters": {"Guest": {"presence": "present"}}}})
    assert not result["valid"]
    assert result["closing_state"] == state

def test_advisory_continuity_preserves_prior_facts():
    state, result = validate({**VALID, "continuity": {"characters": {"Guest": {"presence": "invalid"}, "Stranger": {"presence": "present"}}}})
    assert result["valid"]
    assert result["closing_state"] == state
    assert len(result["warnings"]) == 2

@pytest.mark.parametrize("raw", ["Valid", {**VALID, "valid": "true"}, {**VALID, "issues": REJECT["issues"]}, {**REJECT, "issues": []}])
def test_invalid_verdict(raw):
    with pytest.raises(ValueError):
        d3.parse_result(raw)
