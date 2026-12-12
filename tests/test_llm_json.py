"""Stage-independent syntax repair and explicit prompt contracts."""
import json
import pytest
from llm_json import decode
from prompt_loader import load_prompt
import narrative_planning as planning
from qualification.timeline import event_for, measure


@pytest.mark.parametrize("raw, expected", [
    ('{"a":"one" "b":2}', {"a": "one", "b": 2}),
    ('{"a":[{"b":"text"} {"b":"other"}]}', {"a": [{"b": "text"}, {"b": "other"}]}),
    ('{"a":[1 2]}', {"a": [1, 2]}),
    ('{"a":{"b":"text"', {"a": {"b": "text"}}),
    ('{"a":[1,2,],}', {"a": [1, 2]}),
    ('{"a":"Dialogue: \\"Hi\\", then [walk]."}', {"a": 'Dialogue: "Hi", then [walk].'}),
])
def test_syntax_only(raw, expected):
    assert decode(raw, stage="P2") == expected


@pytest.mark.parametrize("raw", [
    '{"a":', '{"a":"unterminated', '{"a":1,"b":}', '{"a":[1}',
    '{"a":1,"a":2}', '{"a":1 "a":2}', '{"a":NaN}',
    'Here is JSON: {"a":1}', '{"a":"one "quoted" word"}',
    '{"a":1} {"b":2}', '{"a" 1}', '{"a":truefalse}',
])
def test_refuses_ambiguous_or_semantic_repair(raw):
    with pytest.raises(ValueError):
        decode(raw, stage="P5")


def test_repair_logged_and_valid_json_untouched(capsys):
    assert decode('{"a":1}', stage="D1") == {"a": 1}
    assert not capsys.readouterr().out
    assert decode('{"a":1', stage="D1") == {"a": 1}
    line = capsys.readouterr().out.strip()
    event = event_for(line, 1, 0)
    assert event["event"] == "json_repair"
    assert measure([event])["json_repairs"]["D1"] == 1


def test_stage_still_validates_repaired_schema():
    with pytest.raises(ValueError):
        planning.parse_beats('{"beats":[{"beat_number":1 "wrong":"action"}]}', 1)
    assert planning.parse_beats('{"beats":[{"beat_number":1 "beat_text":"Action."}]}', 1) == ["Action."]


@pytest.mark.parametrize("name, keys", [
    ("story_to_beats", {"beats"}),
    ("character_initialization", {"characters"}),
    ("environment_architect", {"overall_location", "name", "appearance", "dimensions", "circulation", "items"}),
    ("director_h3", {"retention_analysis", "detailed_description", "overall_soundscape", "non_diegetic_music"}),
    ("director_h3_validation", {"valid", "issues", "continuity"}),
])
def test_system_prompt_ends_with_explicit_json_structure(name, keys):
    system = load_prompt(name)["system"]
    assert system.rstrip().endswith("}")
    # Each template's last standalone opening brace starts the final example.
    start = system.rfind("\n{\n")
    assert start >= 0
    assert set(json.loads(system[start:])) == keys


def test_p1_accepts_only_nonempty_prose():
    assert planning.parse_expansion('Mara says, "Hello."') == 'Mara says, "Hello."'
    for invalid in ("", "   ", {"story": "Mara"}, '{"story":"Mara"}'):
        with pytest.raises(ValueError):
            planning.parse_expansion(invalid)
