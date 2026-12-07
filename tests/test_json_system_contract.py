"""JSON wire-contract coverage independent of any story or character."""
import json
from unittest.mock import Mock

import minimax


def response(content):
    result = Mock(status_code=200, text="")
    result.json.return_value = {"choices": [{"message": {"content": content}, "finish_reason": "stop"}]}
    return result


def test_structured_schema_is_prompt_only_from_first_request(monkeypatch):
    schema = minimax.build_character_canon_response_format()
    post = Mock(return_value=response('{"characters":[]}'))
    monkeypatch.setattr(minimax.requests, "post", post)
    monkeypatch.setattr(minimax, "append_prompt_history", Mock())
    result = minimax.ask_llm([{"role": "user", "content": "Extract canon."}],
                             response_format=schema, max_retries=1, retry_delay=0)
    assert result == {"characters": []}
    for call in post.call_args_list:
        system = call.kwargs["json"]["messages"][0]
        assert system["role"] == "system"
        assert "Return JSON only" in system["content"]
        assert '"other_facts"' in system["content"]
    post.assert_called_once()
    assert "response_format" not in post.call_args.kwargs["json"]
    history = minimax.append_prompt_history
    assert history.call_args_list[0].kwargs["metadata"]["response_format"] is False


def test_creative_text_json_envelope_is_removed(monkeypatch):
    prose = 'A door opens.\n"Hello."'
    post = Mock(return_value=response(json.dumps({"text": prose})))
    monkeypatch.setattr(minimax.requests, "post", post)
    monkeypatch.setattr(minimax, "append_prompt_history", Mock())
    result = minimax.ask_llm(
        [{"role": "system", "content": "Write raw prose."}, {"role": "user", "content": "Scene."}],
        response_format=None, parse_json_response=False, max_retries=1,
        history_metadata={"purpose": "director_raw_scene_creative"})
    assert result == prose
    assert '{"text":' in post.call_args.kwargs["json"]["messages"][0]["content"]
    assert post.call_count == 1
    assert "response_format" not in post.call_args.kwargs["json"]


def test_canon_recovers_missing_optional_array_and_extra_root_keys(tmp_path):
    llm = Mock(return_value={"characters": [{"name": "Person A", "age": 32,
                "clothing": "coat", "gender": "unknown", "occupation": "artist"}],
                "fields": ["age", "clothing", "gender"]})
    result = minimax.load_or_generate_character_canon(
        "", story="Person A enters.", path=tmp_path / "canon.json", llm_request=llm)
    assert result["characters"][0]["age"] == "32"
    assert result["characters"][0]["occupation"] == "artist"
    llm.assert_called_once()


def test_characterless_story_can_have_empty_canon(tmp_path):
    llm = Mock(return_value={"characters": []})
    result = minimax.load_or_generate_character_canon(
        "", story="Clouds drift.", path=tmp_path / "canon.json", llm_request=llm)
    assert result["characters"] == []
    llm.assert_called_once()


def test_canon_stops_after_one_repair_without_saving_invalid_data(tmp_path):
    import pytest
    llm = Mock(return_value="not JSON")
    path = tmp_path / "canon.json"
    with pytest.raises(ValueError, match="after one repair"):
        minimax.load_or_generate_character_canon(
            "", story="A person enters.", path=path, llm_request=llm)
    assert llm.call_count == 2
    assert not path.exists()
