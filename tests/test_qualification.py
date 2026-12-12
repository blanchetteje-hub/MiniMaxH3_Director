"""Offline checks for the qualification harness; no live Strata or ComfyUI."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

from PIL import Image
import pytest
import requests

from qualification import runner, timeline, worker
from qualification.audit import require, verify_resume
from qualification.faults import remote_outage
from qualification.spec import HERE, EMPTY, load_suite, production_args
from rendering.references import file_digest, save


def test_fixed_suite_and_authored_image(tmp_path):
    cases = load_suite()
    assert list(cases) == ["Q1", "Q2", "Q3", "Q4", "Q5"]
    assert [c["count"] * c["duration"] for c in cases.values()] == [15, 20, 20, 25, 60]
    assert all(c["seed"] == c["llm_seed"] == 42 for c in cases.values())
    assert cases["Q1"]["images"] == cases["Q5"]["images"]
    args = production_args(cases["Q1"], tmp_path)
    assert "--new" in args and "--no-music" in args
    assert args[args.index("--seed") + 1] == "42"
    path = Path(args[args.index("--image1") + 1])
    assert path == HERE / "fixtures" / "mara.png"
    with Image.open(path) as image:
        assert image.size == (208, 304)
        image.verify()
    assert EMPTY.read_bytes() == b""


def test_worker_uses_production_cli_with_isolated_inputs_and_seeds(tmp_path, monkeypatch):
    fake = SimpleNamespace(SETTINGS={"ai_runtime": {"provider": "remote"}},
                           LLM_PURPOSE_PROFILES={"p": {"seed": None}},
                           EXTRACTOR_LLM_SETTINGS={"seed": 99}, main=Mock())
    monkeypatch.setitem(sys.modules, "minimax", fake)
    worker.main(["--case", "Q1", "--runs", str(tmp_path), "--managed",
                 "--remote-override", "http://127.0.0.1:9999/v1/chat/completions"])
    assert fake.LLM_PURPOSE_PROFILES["p"]["seed"] == 42
    assert fake.EXTRACTOR_LLM_SETTINGS["seed"] == 42
    assert fake.CANONICAL_DATA_FILE == fake.PHRASE_EXCLUSIONS_FILE == fake.SUBJECT_DEFINITIONS_FILE == str(EMPTY)
    assert fake.SETTINGS["ai_runtime"]["enabled"] is True
    assert fake.SETTINGS["ai_runtime"]["remote_url"].endswith(":9999/v1/chat/completions")
    assert fake.main.call_args.args[0] == production_args(load_suite()["Q1"], tmp_path)


def test_worker_resume_uses_real_resume_cli(tmp_path, monkeypatch):
    fake = SimpleNamespace(SETTINGS={}, LLM_PURPOSE_PROFILES={},
                           EXTRACTOR_LLM_SETTINGS={}, main=Mock())
    monkeypatch.setitem(sys.modules, "minimax", fake)
    worker.main(["--case", "Q5", "--runs", str(tmp_path), "--resume", str(tmp_path / "run")])
    fake.main.assert_called_once_with(["--run", str(tmp_path / "run")])


def test_crash_hook_requires_durable_commit(tmp_path, monkeypatch):
    from rendering import sequence
    state = {"results": [{"prompt_id": "first"}], "pending": None}
    fake = SimpleNamespace(SETTINGS={}, LLM_PURPOSE_PROFILES={},
                           EXTRACTOR_LLM_SETTINGS={}, main=lambda args: sequence.run())
    monkeypatch.setitem(sys.modules, "minimax", fake)
    monkeypatch.setattr(sequence, "run", lambda: state)
    class Crash(Exception):
        pass
    def crash(code):
        assert code == worker.CRASH_EXIT
        raise Crash
    monkeypatch.setattr(worker.os, "_exit", crash)
    with pytest.raises(Crash):
        worker.main(["--case", "Q1", "--runs", str(tmp_path), "--crash-after", "1"])


def events(lines):
    return [timeline.event_for(line, 1, t) for t, line in enumerate(lines)]


def test_overlap_requires_later_beat_and_real_render_interval():
    evidence = events([
        "Beat 1 accepted; WorldState checkpoint saved.",
        "G3: rendering/collecting segment 1/1",
        "LLM request started: director_h3 (attempt 1/1)",
        "LLM request finished: director_h3 (1.0s)",
        "G4: committed segment 1: clip",
    ])
    result = timeline.measure(evidence)
    assert result["overlaps"] == [{"beat": 2, "segment": 1, "stage": "director_h3", "seconds": 1}]
    sequential = events(["Beat 1 accepted; WorldState checkpoint saved.",
                         "G3: rendering/collecting segment 1/1",
                         "G4: committed segment 1: clip",
                         "LLM request started: director_h3",
                         "LLM request finished: director_h3"])
    assert not timeline.measure(sequential)["overlaps"]
    assert timeline.event_for("model prose: Beat 1 accepted;", 1, 0) is None


def test_outage_evidence_requires_injected_failure_and_gpu_serialization():
    evidence = events([
        "Beat 1 accepted; WorldState checkpoint saved.",
        "GPU lease acquired: comfy",
        "Remote inference unavailable; waiting for local GPU: 503 Server Error qualification_fault",
        "GPU lease releasing: comfy",
        "GPU lease acquired: local",
        "LLM provider response: local",
        "GPU lease releasing: local",
        "GPU lease acquired: comfy",
        "GPU lease releasing: comfy",
    ])
    proxy = [{"request": 6, "status": 200, "injected": False},
             {"request": 7, "status": 503, "injected": True},
             {"request": 8, "status": 200, "injected": False}]
    assert timeline.verify_failover(evidence, proxy)["injected_request"] == 7
    with pytest.raises(ValueError, match="overlap"):
        timeline.verify_failover(evidence[:3] + evidence[4:], proxy)
    with pytest.raises(ValueError, match="handoff"):
        timeline.verify_failover(evidence[:-2], proxy)
    with pytest.raises(ValueError, match="injected"):
        timeline.verify_failover([e for e in evidence if e["event"] != "injected_failover"], proxy)


def test_http_fault_relay_preserves_real_request_and_injects_one_503(monkeypatch):
    # Capture forwarding without contacting Strata. The client still uses a
    # real loopback HTTP connection to the fault relay.
    real_post = requests.post
    response = SimpleNamespace(status_code=200, content=b'{"answer":"real"}',
                               headers={"Content-Type": "application/json"})
    forwarded = Mock(return_value=response)
    monkeypatch.setattr("qualification.faults.requests.post", forwarded)
    with remote_outage("http://upstream.invalid/v1/chat/completions", 2) as (url, evidence):
        statuses = [real_post(url, json={"test": 1}, headers={"Authorization": "Bearer fake"}, timeout=5).status_code
                    for _ in range(3)]
    assert statuses == [200, 503, 200]
    assert forwarded.call_count == 2
    assert all(call.kwargs["headers"]["Authorization"] == "Bearer fake" for call in forwarded.call_args_list)
    assert [row["injected"] for row in evidence] == [False, True, False]
    assert "fake" not in json.dumps(evidence)


def test_resume_detects_regeneration_and_changed_completed_results(tmp_path):
    artifact = tmp_path / "accepted.txt"
    artifact.write_text("unchanged")
    result = {"prompt_id": "original", "sha256": "sample"}
    save(tmp_path / "segments" / "checkpoint.json", {"results": [result, {"prompt_id": "next"}]})
    log = tmp_path / "logs" / "prompt_history.jsonl"
    log.parent.mkdir()
    old = {"metadata": {"entry_type": "request", "purpose": "story_expansion"}}
    new = {"metadata": {"entry_type": "request", "purpose": "director_h3", "beat": 2}}
    log.write_text(json.dumps(old) + "\n" + json.dumps(new) + "\n")
    before = {"results": [result], "files": {"accepted.txt": file_digest(artifact)},
              "director_completed": 1, "history_records": 1}
    assert verify_resume(tmp_path, before, [])["preserved_segments"] == 1
    with pytest.raises(ValueError, match="already committed"):
        verify_resume(tmp_path, before, [{"phase": 2, "event": "render_start", "value": 1}])
    log.write_text(json.dumps(old) + "\n" + json.dumps(old) + "\n")
    with pytest.raises(ValueError, match="planning"):
        verify_resume(tmp_path, before, [])
    log.write_text(json.dumps(old) + "\n" + json.dumps(new) + "\n")
    save(tmp_path / "segments" / "checkpoint.json", {"results": [{"prompt_id": "regenerated"}]})
    with pytest.raises(ValueError, match="render result changed"):
        verify_resume(tmp_path, before, [])


def test_campaign_gate_requires_three_consecutive_q5_and_both_faults(tmp_path, monkeypatch):
    source = {"managed": True}
    save(tmp_path / "campaign.json", {"source": source})
    runtime = {"tracebacks": 0, "overlaps": [{"seconds": 1}]}
    monkeypatch.setattr(runner, "audit_run", lambda *args, **kwargs: {"final_sha256": "test"})
    monkeypatch.setattr(runner, "measure", lambda events: runtime)
    monkeypatch.setattr(runner, "verify_resume", lambda *args: {})
    monkeypatch.setattr(runner, "verify_failover", lambda *args: {})
    def report(n, case, mode="normal", status="pass"):
        path = tmp_path / "attempts" / f"{n:04d}-{case}-{mode}"
        save(path / "report.json", {"source": source, "case": case, "mode": mode,
             "status": status, "run_dir": "runs/run", "audit": {"decoded": True, "final_sha256": "test"},
             "runtime": runtime, "resume": {}, "failover": {}})
        (path / "timeline.jsonl").write_text("")
        save(path / "resume.before.json", {})
        save(path / "proxy.json", [])
    for n, case in enumerate(load_suite(), 1):
        report(n, case)
    assert runner.gate(tmp_path, load_suite())["status"] == "incomplete"
    report(6, "Q5")
    report(7, "Q5")
    report(8, "Q4", "failover")
    report(9, "Q5", "resume")
    assert runner.gate(tmp_path, load_suite())["status"] == "pass"
    report(10, "Q5", status="fail")
    assert runner.gate(tmp_path, load_suite())["status"] == "incomplete"


@pytest.mark.parametrize("stage", ["story_expansion", "story_to_beats", "character_initialization", "environment_architect", "director_h3", "director_h3_validation"])
def test_timeline_preserves_full_stage_identifier(stage):
    for verb, kind in (("started", "llm_start"), ("finished", "llm_end")):
        event = timeline.event_for(f"LLM request {verb}: {stage} (details)", 1, 0)
        assert event["event"] == kind
        assert event["value"] == stage
