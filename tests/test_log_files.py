"""File logging regressions; no LLM or ComfyUI connection."""
import io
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
