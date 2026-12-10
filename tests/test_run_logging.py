import sys
from pathlib import Path
import pytest

import minimax
from run_logging import run_logs


def test_run_logs_isolate_runs_and_preserve_resume(tmp_path, monkeypatch):
    shared_console = tmp_path / "shared-console.txt"
    shared_history = tmp_path / "shared-history.txt"
    monkeypatch.setattr(minimax, "CONSOLE_LOG_FILE", str(shared_console))
    monkeypatch.setattr(minimax, "PROMPT_HISTORY_FILE", str(shared_history))
    first, second = tmp_path / "first", tmp_path / "second"
    with run_logs(first, minimax):
        print("first console")
        minimax.console_log("first engine")
        minimax.append_prompt_history([{"role": "user", "content": "first prompt"}])
    with run_logs(second, minimax):
        print("second console", file=sys.stderr)
        minimax.append_prompt_history([{"role": "user", "content": "second prompt"}])
    with pytest.raises(ValueError, match="resume failed"):
        with run_logs(first, minimax):
            minimax.append_prompt_history([{"role": "assistant", "content": "resume response"}])
            raise ValueError("resume failed")
    first_console = (first / "logs/console_logs.txt").read_text()
    second_console = (second / "logs/console_logs.txt").read_text()
    assert first_console.count("first engine") == 1
    assert first_console.count("Run invocation") == 2
    assert "first console" in first_console
    assert "ValueError: resume failed" in first_console
    assert "second console" not in first_console
    assert "second console" in second_console
    assert "first console" not in second_console
    for root, expected in ((first, ["first prompt", "resume response"]), (second, ["second prompt"])):
        path = root / "logs/prompt_history.txt"
        records = minimax._load_prompt_history(path)
        assert [r["messages"][0]["content"] for r in records] == expected
        assert len(path.with_suffix(".jsonl").read_text().splitlines()) == len(expected)
    assert minimax.CONSOLE_LOG_FILE == str(shared_console)
    assert minimax.PROMPT_HISTORY_FILE == str(shared_history)
    assert not shared_console.exists()
    assert not shared_history.exists()
