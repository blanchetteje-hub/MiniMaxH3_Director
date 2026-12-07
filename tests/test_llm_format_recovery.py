"""Regression coverage for recoverable LLM formatting failures."""
import json
from unittest.mock import Mock

import minimax


def test_subject_reasoning_alias_is_accepted():
    raw = [
        {"subject": "Susie", "present": True, "reasoning": "Already inside."},
        {"subject": "Calvin", "present": False, "reasoning": "Enters later."},
    ]
    assert minimax.parse_initial_location_subjects(raw, ["Susie", "Calvin"]) == [
        {"name": "Susie", "present": True, "reason": "Already inside."},
        {"name": "Calvin", "present": False, "reason": "Enters later."},
    ]


def test_canon_recovery_reuses_matching_saved_facts(tmp_path):
    path = tmp_path / "character_canon.json"
    reply = {"characters": [
        {"name": "Susie", "age": "20", "clothing": "N/A", "gender": "female",
         "other_facts": [{"field": "Hair Color", "value": "Brown"},
                         {"field": "hair_color", "value": "brown"}]},
    ]}
    llm = Mock(return_value=reply)
    saved = minimax.load_or_generate_character_canon(
        "", story="Susie enters.", path=path, llm_request=llm,
    )
    assert saved["characters"][0]["hair_color"] == "Brown"
    recovered = minimax.load_or_generate_character_canon(
        "", story="Susie enters.", path=path, llm_request=llm, reuse_saved=True,
    )
    assert recovered == saved
    assert llm.call_count == 1


def test_canon_retries_invalid_field_with_feedback(tmp_path):
    invalid = {"characters": [
        {"name": "Susie", "age": "20", "clothing": "N/A", "gender": "female",
         "other_facts": [{"field": "age", "value": "21"}]},
    ]}
    valid = {"characters": [{**invalid["characters"][0], "other_facts": []}]}
    llm = Mock(side_effect=[invalid, valid])
    minimax.load_or_generate_character_canon(
        "", story="Susie enters.", path=tmp_path / "canon.json", llm_request=llm,
    )
    assert llm.call_count == 2
    assert "duplicates field" in llm.call_args.args[0][-1]["content"]


def test_structured_output_failed_502_allows_fallback():
    response = Mock(status_code=502, text=json.dumps(
        {"error": {"code": "structured_output_failed"}}
    ))
    assert minimax._llm_host_rejected_response_format(response)
    response.text = "Bad Gateway"
    assert not minimax._llm_host_rejected_response_format(response)
