from rendering import references, workflows
from types import SimpleNamespace

def test_independent_picture_without_subject(tmp_path):
    image = tmp_path / "room.png"
    image.write_bytes(b"fixture")
    engine = SimpleNamespace(parse_subject_registry=lambda _: {},
        COMFY_INPUT=str(tmp_path), _validate_comfy_input_image=lambda *_: (str(image), None))
    sources = references.independent_sources(engine, "", {1: "room.png"})
    assert sources["1"]["sha256"] == references.file_digest(image)

def test_bind_independent_and_owned_picture():
    prompt = "subject_definitions:\n<Subject 1> is June, referenced in <Picture 2>.\n<Picture 1> is a room.\nretention_analysis:\nNone\ndetailed_description:\n[Shot 1] <Picture 1> and <Picture 2>.\noverall_soundscape:\nQuiet\nnon_diegetic_music:\nNone"
    registry = {1: {"name": "June", "picture_ids": [2]}}
    bound, assets = workflows.bind(prompt, {"june": {"name": "June"}}, lambda _: registry,
        pictures={1: {"name": "Picture 1"}})
    assert [a["subject_id"] for a in assets] == [1, None]
    assert "[Shot 1] <Picture 2> and <Picture 1>." in bound
