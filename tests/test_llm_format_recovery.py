"""Regression coverage for recoverable LLM formatting failures."""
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


def test_http_failure_does_not_trigger_schema_fallback(monkeypatch):
    response = Mock(status_code=502, text='{"error":{"code":"structured_output_failed"}}')
    response.raise_for_status.side_effect = minimax.requests.HTTPError("502")
    post = Mock(return_value=response)
    monkeypatch.setattr(minimax.requests, "post", post)
    monkeypatch.setattr(minimax, "append_prompt_history", Mock())
    result = minimax.ask_llm(
        [{"role": "user", "content": "Extract canon."}],
        response_format=minimax.build_character_canon_response_format(),
        max_retries=1, retry_delay=0,
    )
    assert result == ""
    post.assert_called_once()
    assert "response_format" not in post.call_args.kwargs["json"]
