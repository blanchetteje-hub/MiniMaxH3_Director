"""File logging regressions; no LLM or ComfyUI connection."""
import io
import tempfile
import unittest
from unittest.mock import Mock, patch
import json
from pathlib import Path

import minimax
from tests.LLM import llama_client


def test_runtime_log_defaults_are_under_logs():
    assert Path(minimax.CONSOLE_LOG_FILE) == Path(minimax.SCRIPT_DIR) / "logs" / "console_logs.txt"
    assert Path(minimax.PROMPT_HISTORY_FILE) == Path(minimax.SCRIPT_DIR) / "logs" / "prompt_history.txt"
    assert Path(llama_client.PROMPT_HISTORY_FILE) == Path(minimax.PROMPT_HISTORY_FILE)


def test_console_log_creates_directory_and_resets(tmp_path, monkeypatch):
    path = tmp_path / "logs" / "console_logs.txt"
    monkeypatch.setattr(minimax, "CONSOLE_LOG_FILE", str(path))
    stream = io.StringIO()
    minimax.console_log("first", file=stream)
    assert path.read_text(encoding="utf-8") == stream.getvalue() == "first\n"
    minimax.reset_console_logs()
    assert path.read_text(encoding="utf-8") == ""


def test_prompt_history_jsonl_matches_readable_history_and_resets(tmp_path):
    path = tmp_path / "logs" / "prompt_history.txt"
    jsonl = path.with_suffix(".jsonl")
    messages = [
        {"role": "system", "content": "Line one\nLine two — café"},
        {"role": "user", "content": "Return JSON"},
    ]
    for append, reset in (
        (minimax.append_prompt_history, minimax.reset_prompt_history),
        (llama_client._append_prompt_history, llama_client._reset_prompt_history),
    ):
        reset(path)
        assert jsonl.read_text(encoding="utf-8") == ""
        append(messages, path=path, metadata={"entry_type": "request"})
        append([{"role": "assistant", "content": '{"invalid":'}], path=path,
               metadata={"entry_type": "response", "finish_reason": "length"})
        records = [json.loads(line) for line in jsonl.read_text(encoding="utf-8").splitlines()]
        assert records == minimax._load_prompt_history(path)
        assert records[0]["messages"] == messages
        assert records[1]["messages"][0]["content"] == '{"invalid":'
        reset(path)
        assert jsonl.read_text(encoding="utf-8") == ""
        assert minimax._load_prompt_history(path) == []


class ReasoningHistoryTests(unittest.TestCase):
    def test_raw_reasoning_round_trips_both_formats_and_legacy_records(self):
        reasoning = "First thought — café\n" + "=" * 72 + "\nNext thought\r\n"
        assistant = {"role": "assistant", "content": '{"done": true}',
                     "reasoning_content": reasoning}
        with tempfile.TemporaryDirectory() as directory:
            for append in (minimax.append_prompt_history, llama_client._append_prompt_history):
                path = Path(directory) / "history.txt"
                minimax.reset_prompt_history(path)
                append([{"role": "user", "content": "Prompt"}], path=path)
                append([assistant], path=path)
                append([{"role": "user", "content": "Next"}], path=path)
                records = [json.loads(line) for line in path.with_suffix(".jsonl").read_text().splitlines()]
                self.assertEqual(records, minimax._load_prompt_history(path))
                self.assertEqual(records[1]["messages"], [assistant])
                self.assertIn(reasoning.encode(), path.read_bytes())

    def test_every_text_call_records_host_reasoning_before_validation(self):
        host_message = {"role": "assistant", "content": '{"done":true}',
                        "reasoning_content": "First\nSecond."}
        response = Mock(status_code=200, text="")
        response.json.return_value = {
            "choices": [{"message": host_message, "finish_reason": "stop"}],
            "usage": {"completion_tokens": 12},
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history.txt"
            real_append = minimax.append_prompt_history
            with patch.object(minimax.requests, "post", return_value=response), \
                 patch.object(minimax, "append_prompt_history", side_effect=lambda messages, metadata=None: real_append(messages, path=path, metadata=metadata)), \
                 patch.object(minimax, "estimate_message_tokens", return_value=10):
                result = minimax.ask_llm(
                    [{"role": "system", "content": "Return JSON."},
                     {"role": "user", "content": "Task"}],
                    parse_json_response=False, complete_prompt=True, max_retries=1,
                )
                self.assertEqual(result, host_message["content"])
                # Hosts that do not expose reasoning must not produce invented text.
                response.json.return_value["choices"][0]["message"] = {"content": "{}"}
                minimax.ask_llm([{"role": "user", "content": "Task"}],
                                parse_json_response=False, complete_prompt=True, max_retries=1)
            records = minimax._load_prompt_history(path)
            self.assertEqual([r["metadata"]["entry_type"] for r in records],
                             ["request", "response", "request", "response"])
            self.assertEqual(records[1]["messages"], [host_message])
            self.assertTrue(records[1]["metadata"]["reasoning_returned"])
            self.assertEqual(records[1]["metadata"]["usage"], {"completion_tokens": 12})
            self.assertFalse(records[3]["metadata"]["reasoning_returned"])

    def test_vision_response_preserves_reasoning(self):
        host_message = {"content": "{}", "reasoning": "Observed the frame."}
        response = Mock(status_code=200, text="")
        response.json.return_value = {"choices": [{"message": host_message, "finish_reason": "stop"}]}
        with patch.object(minimax, "_vision_image_data_url", return_value="data:image/png;base64,AAA"), \
             patch.object(minimax.requests, "post", return_value=response), \
             patch.object(minimax, "append_prompt_history") as history:
            self.assertEqual(minimax.ask_vision_model(["frame.png"], "", 1, max_retries=1), {})
            self.assertEqual(history.call_args.args[0], [{"role": "assistant", **host_message}])
            self.assertTrue(history.call_args.kwargs["metadata"]["reasoning_returned"])
