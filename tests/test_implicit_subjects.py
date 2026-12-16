"""Implicit ownership is decided by P4, persisted, and consumed by D1/G1/G2."""
import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from PIL import Image

import character_initialization as p4
import minimax
import pipeline
from rendering import references, workflows
from tests.test_character_initialization import character
from tests.test_director_h3 import response
from tests.test_environment_initialization import fixture
from tests.test_pipeline_direct_repeat import project, render, cli, purposes


STORY = "Amy stands behind the counter and lines up mugs. John enters. A passerby looks in."
BEAT = "Amy lines up mugs as John enters."
CAST = [character("Passerby"), character("John"), character("Amy")]


@pytest.fixture
def images(project, monkeypatch):
    monkeypatch.setattr(minimax, "COMFY_INPUT", str(project))
    for name in ("amy.png", "john.png", "room.png"):
        Image.new("RGB", (4, 4), "red").save(project/name)
    return project


def replies(*, implicit=True):
    cast = {"characters": CAST}
    if implicit:
        cast["image_subjects"] = ["Amy", "John"]
    direction = response()
    direction["detailed_description"] = (
        "[Shot 1] Amy stands beside John.\nAt 00:08.000 seconds, Amy lines up a mug."
    )
    return Mock(side_effect=[STORY, json.dumps({"beats": [{"beat_number": 1, "beat_text": BEAT}]}),
        json.dumps(cast), json.dumps(fixture()), json.dumps(direction),
        json.dumps({"valid": True, "issues": [], "continuity": {}})])


def test_picture_declarations_never_create_subjects():
    text = "<Picture 1> is an independent authored visual reference.\n<Picture 2> is Room.\n<Subject 3> is Amy, referenced in <Picture 3>."
    registry = minimax.parse_subject_registry(text)
    assert set(registry) == {3}
    assert registry[3]["name"] == "Amy"


@pytest.mark.parametrize("names", [[], ["Amy"], ["Amy", "Amy"], ["Amy", "Unknown"], ["Amy", "john"]])
def test_invalid_assignments_rejected(names):
    with pytest.raises(ValueError):
        p4.parse_result({"characters": CAST, "image_subjects": names}, implicit_pictures=[1, 2])


def test_order_uses_main_character_list_not_cast_order():
    result = p4.parse_result({"characters": CAST, "image_subjects": ["Amy", "John"]},
                             implicit_pictures=[4, 1])
    assert result["picture_assignments"] == {"1": "Amy", "4": "John"}
    assert result["characters"][0]["name"] == "Passerby"
    assert p4.parse_result({"characters": CAST})["characters"] == result["characters"]


def test_story_only_without_images_retains_dynamic_cast(project, render, monkeypatch):
    model = replies(implicit=False)
    monkeypatch.setattr(minimax, "ask_llm", model)
    root = pipeline.run(cli(project, "--story", STORY), minimax)
    assert "picture_assignments" not in references.read(root/"characters.json")
    plan = render.g1.call_args.args[0]
    assert all(not job["identity_sources"] for job in plan["jobs"])


def test_implicit_pipeline_resume_and_direct_reuse(images, render, monkeypatch):
    args = cli(images, "--story", STORY, "--image4", "john.png", "--image1", "amy.png")
    model = replies()
    monkeypatch.setattr(minimax, "ask_llm", model)
    root = pipeline.run(args, minimax)
    identity = references.read(root/"inputs.json")
    assert identity["subjects"] == "" and identity["pictures"] == {} and identity["authored"] == {}
    assert set(identity["implicit_pictures"]) == {"1", "4"}
    artifact = references.read(root/"characters.json")
    assert artifact["picture_assignments"] == {"1": "Amy", "4": "John"}
    p4_request = model.call_args_list[2].args[0]
    assert "<Picture 1>, <Picture 4>" in p4_request[1]["content"]
    assert "first narrative introduction" in p4_request[0]["content"]
    prompt = (root/"director"/"beat_001_h3.txt").read_text()
    assert "<Subject 1> is Amy, referenced in <Picture 1>." in prompt
    assert "<Subject 4> is John, referenced in <Picture 4>." in prompt
    plan = render.g1.call_args.args[0]
    jobs = {job["name"]: job for job in plan["jobs"]}
    assert jobs["Amy"]["identity_sources"][0]["image_name"] == "amy.png"
    assert jobs["John"]["identity_sources"][0]["image_name"] == "john.png"
    assert not jobs["Passerby"]["identity_sources"]
    assert not any(job["kind"] == "picture" for job in plan["jobs"])
    assets = {job["name"].casefold(): {"name": job["name"]} for job in plan["jobs"] if job["kind"] == "character"}
    bound, bindings = workflows.bind(prompt, assets, minimax.parse_subject_registry)
    assert [(b["subject_id"], b["name"]) for b in bindings] == [(1, "Amy"), (4, "John")]
    assert "<Picture 2> defines the identity" in bound

    model.reset_mock()
    model.side_effect = AssertionError("resume must not infer")
    resume = pipeline.parse_args(minimax, ["--run", str(root), "--test-prompt-generation"])
    assert pipeline.run(resume, minimax) == root
    model.assert_not_called()
    direction = response()
    direction["detailed_description"] = "[Shot 1] Amy stands beside John.\nAt 00:08.000 seconds, Amy lines up a mug."
    model.side_effect = [json.dumps(direction), json.dumps({"valid": True, "issues": [], "continuity": {}})]
    fresh = pipeline.run(cli(images, "--direct-and-generate", "--planning-run", str(root)), minimax)
    assert fresh != root
    assert purposes(model) == ["director_h3", "director_h3_validation"]
    assert references.read(fresh/"characters.json") == artifact
    assert render.g1.call_args.args[0] == plan


def test_explicit_subject_and_independent_picture_preserved(images, render, monkeypatch):
    Path(minimax.SUBJECT_DEFINITIONS_FILE).write_text(
        "<Subject 2> is Amy, referenced in <Picture 2>.\n<Picture 1> is Room.\n")
    model = replies(implicit=False)
    monkeypatch.setattr(minimax, "ask_llm", model)
    root = pipeline.run(cli(images, "--story", STORY, "--image1", "room.png", "--image2", "amy.png"), minimax)
    assert "implicit_pictures" not in references.read(root/"inputs.json")
    assert "picture_assignments" not in references.read(root/"characters.json")
    jobs = {job["name"]: job for job in render.g1.call_args.args[0]["jobs"]}
    assert jobs["Amy"]["identity_sources"][0]["image_name"] == "amy.png"
    assert jobs["Picture 1"]["kind"] == "picture"
    assert jobs["Picture 1"]["identity_sources"][0]["image_name"] == "room.png"


def test_direct_standalone_requires_matching_assignments(images, monkeypatch):
    model = Mock(side_effect=AssertionError("No inference allowed"))
    monkeypatch.setattr(minimax, "ask_llm", model)
    with pytest.raises(ValueError, match="lacks matching implicit Picture assignments"):
        pipeline.run(cli(images, "--direct-and-generate", "--image1", "amy.png"), minimax)
    model.assert_not_called()


def test_checkpoint_assignment_validation(tmp_path):
    path = tmp_path/"canon.json"
    artifact, *_ = p4.initialize(STORY, STORY, [BEAT], implicit_pictures=[1, 4],
        llm_request=Mock(return_value={"characters": CAST, "image_subjects": ["Amy", "John"]}), path=path)
    assert p4.load_artifact(path, implicit_pictures=[1, 4]) == artifact
    bad = {**artifact, "picture_assignments": {"1": "Amy", "4": "Amy"}}
    with pytest.raises(ValueError, match="distinct"):
        p4.validate_artifact(bad, implicit_pictures=[1, 4])
    with pytest.raises(ValueError, match="cannot override"):
        p4.reference_definitions(artifact, "<Subject 1> is John.")


def test_picture_only_definition_selects_explicit_mode(images, monkeypatch):
    Path(minimax.SUBJECT_DEFINITIONS_FILE).write_text("<Picture 1> is Room.\n")
    identity = pipeline.collect_inputs(cli(images, "--story", STORY, "--image1", "room.png"), minimax)
    assert "implicit_pictures" not in identity
    assert set(identity["pictures"]) == {"1"}
    assert identity["authored"] == {}
    assert minimax.parse_subject_registry(identity["subjects"]) == {}


def test_excess_images_fail_before_direction(images, monkeypatch):
    model = Mock(side_effect=[STORY, json.dumps({"beats": [{"beat_number": 1, "beat_text": BEAT}]}),
        json.dumps({"characters": CAST, "image_subjects": ["Amy"]})])
    monkeypatch.setattr(minimax, "ask_llm", model)
    with pytest.raises(p4.CharacterInitializationError, match="Not enough eligible main characters"):
        pipeline.run(cli(images, "--story", STORY, "--image1", "amy.png", "--image2", "john.png"), minimax)
    assert purposes(model) == ["story_expansion", "story_to_beats", "character_initialization"]
    root = next((images/"runs").iterdir())
    assert not (root/"characters.json").exists()
    assert not (root/"director").exists()
