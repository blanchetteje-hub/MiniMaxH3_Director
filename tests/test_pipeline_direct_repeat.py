"""Direct reuse and repeated execution through the real CLI orchestration."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import character_initialization as character_stage
import environment_initialization as environment_stage
import minimax
import pipeline
from rendering import references
from tests.test_character_initialization import character
from tests.test_director_h3 import response
from tests.test_environment_initialization import fixture


BEAT = "Amy stands behind the counter and lines up clay mugs."


@pytest.fixture
def project(tmp_path, monkeypatch):
    for setting, name in (
        ("STORY_FILE", "story.txt"), ("BEATS_FILE", "beats.txt"),
        ("CHARACTER_CANON_FILE", "character_canon.json"),
        ("ENVIRONMENT_CANON_FILE", "environment_canon.json"),
        ("SUBJECT_DEFINITIONS_FILE", "subjects.txt"),
        ("CANONICAL_DATA_FILE", "canonical_data.txt"),
        ("PHRASE_EXCLUSIONS_FILE", "exclusions.txt"),
    ):
        monkeypatch.setattr(minimax, setting, str(tmp_path / name))
    Path(minimax.BEATS_FILE).write_text(BEAT + "\n")
    character_stage.initialize(BEAT, BEAT, [BEAT],
        llm_request=Mock(return_value={"characters": [character("Amy")]}),
        path=minimax.CHARACTER_CANON_FILE)
    environment_stage.initialize(BEAT, BEAT, [BEAT],
        llm_request=Mock(return_value=fixture()), path=minimax.ENVIRONMENT_CANON_FILE)
    monkeypatch.setattr(minimax, "LLM_HOST_URL", "http://localhost:1234")
    monkeypatch.setattr(minimax, "SETTINGS", {**minimax.SETTINGS, "ai_runtime": {}})
    return tmp_path


def cli(project, *flags):
    return pipeline.parse_args(minimax, ["8", "1", "--run-dir", str(project/"runs"), *flags])


@pytest.fixture
def render(monkeypatch):
    """Keep real direction and orchestration, isolate GPU and media boundaries."""
    for name in ("validate_runtime_environment", "verify_global_loras"):
        monkeypatch.setattr(minimax, name, Mock())
    plan = Mock(wraps=references.plan)
    monkeypatch.setattr(references, "plan", plan)
    def execute(plan, directory, backend):
        references.save(directory/"manifest.json", {"plan": plan})
    g1 = Mock(side_effect=execute)
    monkeypatch.setattr(references, "execute", g1)
    g2 = Mock(return_value={"jobs": [{"segment": 1}]})
    monkeypatch.setattr(pipeline.workflows, "plan_jobs", g2)
    g4 = Mock()
    monkeypatch.setattr(pipeline.sequence, "run", g4)
    monkeypatch.setattr(pipeline.stitching, "accepted_clips", Mock(return_value=[]))
    def assemble(clips, path):
        path.write_bytes(b"mock video")
        return {"file": str(path)}
    g5 = Mock(side_effect=assemble)
    monkeypatch.setattr(pipeline.stitching, "assemble", g5)
    return SimpleNamespace(plan=plan, g1=g1, g2=g2, g4=g4, g5=g5)


def model_replies(repeats, full=False):
    direct = [json.dumps(response()), json.dumps({"valid": True, "issues": [], "continuity": {}})]
    planning = [BEAT, json.dumps({"beats": [{"beat_number": 1, "beat_text": BEAT}]}),
                json.dumps({"characters": [character("Amy")]}), json.dumps(fixture())]
    return Mock(side_effect=((planning if full else []) + direct) * repeats)


def purposes(model):
    return [call.kwargs["history_metadata"]["purpose"] for call in model.call_args_list]


def test_direct_repeat_and_resume(project, render, monkeypatch):
    model = model_replies(2)
    monkeypatch.setattr(minimax, "ask_llm", model)
    original = {path: Path(path).read_bytes() for path in
                (minimax.BEATS_FILE, minimax.CHARACTER_CANON_FILE, minimax.ENVIRONMENT_CANON_FILE)}
    last = pipeline.run(cli(project, "--direct-and-generate", "--repeat", "2", "--seed", "42"), minimax)
    roots = list((project/"runs").iterdir())
    assert len(roots) == 2 and last in roots
    manifests = [references.read(root/"inputs.json") for root in roots]
    assert sorted(m["seed"] for m in manifests) == [42, 43]
    assert sorted(m["llm_seed"] for m in manifests) == [42, 43]
    assert manifests[0]["reused_planning"] == manifests[1]["reused_planning"]
    for root in roots:
        assert (root/"final.mp4").is_file()
        assert (root/"director"/"beat_001_h3.txt").is_file()
        assert references.read(root/"characters.json") == json.loads(original[minimax.CHARACTER_CANON_FILE])
        assert references.read(root/"environment.json") == json.loads(original[minimax.ENVIRONMENT_CANON_FILE])
    assert purposes(model) == ["director_h3", "director_h3_validation"] * 2
    assert [call.kwargs["seed"] for call in render.plan.call_args_list] == [42, 43]
    assert [stage.call_count for stage in (render.g1, render.g2, render.g4, render.g5)] == [2]*4
    assert all(Path(path).read_bytes() == data for path, data in original.items())

    # A previous pipeline run can be used without today's global inputs.
    for path in original:
        Path(path).unlink()
    model.reset_mock()
    model.side_effect = model_replies(1).side_effect
    fresh = pipeline.run(cli(project, "--direct-and-generate", "--planning-run", str(last)), minimax)
    assert fresh not in roots
    assert purposes(model) == ["director_h3", "director_h3_validation"]
    model.reset_mock()
    model.side_effect = AssertionError("Resume must use accepted checkpoints")
    args = pipeline.parse_args(minimax, ["--run", str(last), "--test-prompt-generation"])
    assert pipeline.run(args, minimax) == last
    model.assert_not_called()


@pytest.mark.parametrize("name", ["BEATS_FILE", "CHARACTER_CANON_FILE", "ENVIRONMENT_CANON_FILE"])
def test_missing_prerequisite(project, monkeypatch, name):
    Path(getattr(minimax, name)).unlink()
    model = Mock(side_effect=AssertionError("No inference on missing prerequisite"))
    monkeypatch.setattr(minimax, "ask_llm", model)
    with pytest.raises(ValueError, match="requires existing planning artifact"):
        pipeline.run(cli(project, "--direct-and-generate"), minimax)
    model.assert_not_called()
    assert not (project/"runs").exists()


def test_invalid_canon_and_wrong_beat_count(project, monkeypatch):
    model = Mock(side_effect=AssertionError("No inference on invalid prerequisite"))
    monkeypatch.setattr(minimax, "ask_llm", model)
    Path(minimax.ENVIRONMENT_CANON_FILE).write_text("{}")
    with pytest.raises(ValueError, match="invalid prerequisite.*environment_canon.json"):
        pipeline.run(cli(project, "--direct-and-generate"), minimax)
    args = cli(project, "--direct-and-generate")
    args.total_segments = 2
    with pytest.raises(ValueError, match="invalid prerequisite.*beats.txt"):
        pipeline.run(args, minimax)
    model.assert_not_called()


def test_repeat_full_pipeline(project, render, monkeypatch):
    Path(minimax.STORY_FILE).write_text(BEAT)
    model = model_replies(2, full=True)
    monkeypatch.setattr(minimax, "ask_llm", model)
    pipeline.run(cli(project, "--repeat", "2"), minimax)
    assert purposes(model) == ["story_expansion", "story_to_beats", "character_initialization",
        "environment_architect", "director_h3", "director_h3_validation"] * 2
    assert len(list((project/"runs").iterdir())) == 2
    assert render.g5.call_count == 2


def test_indefinite_interrupt_releases_run_context(project, monkeypatch):
    previous = minimax.ACTIVE_PIPELINE_RUNTIME
    logs = minimax.CONSOLE_LOG_FILE, minimax.PROMPT_HISTORY_FILE
    execute = Mock(side_effect=[project, project, KeyboardInterrupt()])
    monkeypatch.setattr(pipeline, "execute_run", execute)
    args = cli(project, "--direct-and-generate", "--repeat", "0")
    with pytest.raises(KeyboardInterrupt):
        pipeline.run(args, minimax)
    assert execute.call_count == 3
    assert minimax.ACTIVE_PIPELINE_RUNTIME is previous
    assert (minimax.CONSOLE_LOG_FILE, minimax.PROMPT_HISTORY_FILE) == logs
    manifests = [references.read(root/"inputs.json") for root in (project/"runs").iterdir()]
    assert sorted(m["seed"] for m in manifests) == [1, 2, 3]


def test_default_and_cli_conflicts(project):
    assert cli(project).repeat == 1
    assert not cli(project).repeat_requested
    for flags in (["--repeat", "-1"], ["--direct-and-generate", "--existing"],
                  ["--direct-and-generate", "--test-prompt-generation"],
                  ["--repeat", "2", "--director-only"], ["--planning-run", "foo"]):
        with pytest.raises(SystemExit):
            cli(project, *flags)
    with pytest.raises(SystemExit):
        pipeline.parse_args(minimax, ["--run", "foo", "--repeat", "2"])


def test_llm_seed_reaches_transport(monkeypatch):
    runtime = SimpleNamespace(llm_seed=123, post=Mock())
    runtime.post.return_value.json.return_value = {
        "choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]}
    monkeypatch.setattr(minimax, "ACTIVE_PIPELINE_RUNTIME", runtime)
    monkeypatch.setattr(minimax, "append_prompt_history", Mock())
    minimax.ask_llm([{"role": "user", "content": "Task"}],
        history_metadata={"purpose": "director_h3"}, max_retries=1)
    assert runtime.post.call_args.kwargs["json"]["seed"] == 123


def test_interrupted_parallel_run_cancels_pending_work(project, render, monkeypatch):
    monkeypatch.setattr(minimax, "LLM_HOST_URL", "http://remote.example:1234")
    future = Mock()
    future.done.return_value = False
    executor = Mock()
    executor.submit.return_value = future
    executor.__enter__ = Mock(return_value=executor)
    executor.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(pipeline, "ThreadPoolExecutor", Mock(return_value=executor))

    def interrupt(*args, on_accepted, **kwargs):
        on_accepted(1)
        raise KeyboardInterrupt()
    monkeypatch.setattr(pipeline.director_sequence, "run", interrupt)
    with pytest.raises(KeyboardInterrupt):
        pipeline.run(cli(project, "--direct-and-generate", "--repeat", "0"), minimax)
    future.cancel.assert_called_once()
    executor.__exit__.assert_called_once()
    assert len(list((project/"runs").iterdir())) == 1
