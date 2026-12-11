"""Compact settings inherit profile and global defaults without altering dispatch."""
from unittest.mock import Mock, patch

import pytest

import minimax


def test_retired_settings_are_not_configurable():
    defaults = minimax.SETTINGS["llm"]["defaults"]
    assert not {
        "STORY_PIPELINE_CONTEXT_TOKEN_BUDGET", "DIRECTOR_RAW_SCENE_ATTEMPTS",
        "DIRECTOR_RAW_SCENE_REPAIR_ATTEMPTS", "DIRECTOR_RAW_REFINER_ATTEMPTS",
    }.intersection(defaults)
    assert not {
        "story_to_beats_repair", "beat_destination_presence_extract",
        "director_h3_soundscape", "director_h3_music",
        "director_raw_scene_coherence", "combined_continuity",
        "beat_instruction_review",
    }.intersection(minimax.LLM_PURPOSE_PROFILES)


def test_purpose_inherits_profile_and_can_override_thinking():
    entry = {"profile": "SMART_EXTRACTOR_LLM_SETTINGS"}
    profile = minimax._resolve_purpose_profile(entry)
    assert profile is minimax._LLM_PROFILES["SMART_EXTRACTOR_LLM_SETTINGS"]
    custom = minimax._resolve_purpose_profile({**entry, "thinking_budget_tokens": 7168})
    assert custom == {**profile, "thinking_budget_tokens": 7168}
    assert profile["thinking_budget_tokens"] != custom["thinking_budget_tokens"]
    with pytest.raises(TypeError):
        custom["thinking_budget_tokens"] = 1


@pytest.mark.parametrize("purpose", ["story_expansion", "story_to_beats", "character_initialization", "environment_architect", "director_h3", "director_h3_validation"])
def test_compact_settings_resolve_to_actual_request(purpose):
    llm = minimax.SETTINGS["llm"]
    entry = llm["purposes"][purpose]
    raw = llm["profiles"][entry["profile"]]
    defaults = llm["defaults"]
    thinking = entry.get("thinking_budget_tokens", raw["thinking_budget_tokens"])
    completion = entry.get("max_tokens", defaults["LLM_DEFAULT_MAX_OUTPUT_TOKENS"])
    context = entry.get("context_token_budget", defaults["LLM_CONTEXT_TOKEN_BUDGET"])
    expected_completion = min(completion, context - defaults["LLM_CONTEXT_SAFETY_TOKENS"] - 10)
    response = Mock(status_code=200, text="")
    response.json.return_value = {
        "choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}],
    }
    with patch.object(minimax.requests, "post", return_value=response) as post, \
         patch.object(minimax, "append_prompt_history"), \
         patch.object(minimax, "estimate_message_tokens", return_value=10):
        minimax.ask_llm([{"role": "system", "content": "Return JSON."},
                         {"role": "user", "content": "Task"}],
                        history_metadata={"purpose": purpose}, complete_prompt=True,
                        single_content_attempt=True, max_retries=1, parse_json_response=False)
    payload = post.call_args.kwargs["json"]
    assert payload["thinking_budget_tokens"] == thinking
    assert payload["max_tokens"] == expected_completion
    assert payload["reasoning_budget_message"] == raw.get("reasoning_budget_message", defaults["REASONING_BUDGET_MESSAGE"])
    assert payload["chat_template_kwargs"]["enable_thinking"] == raw.get("enable_thinking", defaults["ENABLE_THINKING"])
    assert payload["temperature"] == raw["temperature"]
