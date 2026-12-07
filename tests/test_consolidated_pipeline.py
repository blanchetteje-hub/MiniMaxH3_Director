"""Production Option B regressions: count actual inference requests, not helpers."""
from pathlib import Path

import pytest

import minimax
from tests.test_world_state_event_extraction import state_with_entities, event


VALID = {"valid": True, "issue": ""}


def fake_model(responses):
    calls = []
    queue = iter(responses)
    def request(messages, **kwargs):
        purpose = kwargs["history_metadata"]["purpose"]
        calls.append(purpose)
        expected, result = next(queue)
        assert purpose == expected, (purpose, expected)
        return result
    return request, calls


def bundle_for(state, beat="Amy smiles.", duration=8):
    return {
        "segment": 1, "current_duration": duration, "conditioning_mode": "initial",
        "current_beat_text": beat, "assigned_source": beat,
        "subject_definitions": "<Subject 1> is Amy.\n<Subject 2> is Goblin.",
        "messages": [{"role": "user", "content": "CURRENT BEAT\n" + beat}],
        "world_state_opening": state, "opening_state_sha256": minimax.world_state_sha256(state),
    }


def refinement(timestamps, cameras=None, edits=None):
    return {"timing": {"status": "ok", "timestamps": timestamps},
        "cameras": cameras or [""] * len(timestamps), "pronoun_edits": edits or []}


def audit(events=None, **checks):
    return {"physical": VALID, "prop_state": VALID, "timing": VALID,
            "events": {"events": events or []}, **checks}


def audio(music=True):
    response = {"soundscape": {"overall_soundscape": "Quiet room ambience."}}
    if music:
        response["music"] = {"non_diegetic_music": "N/A"}
    return response


def test_five_call_segment_keeps_creative_separate(monkeypatch):
    state, _ = state_with_entities()
    model, calls = fake_model([
        ("segment_preparation", {"subjects": {"subjects": []},
            "wardrobes": [], "props": {"props": []}}),
        ("director_raw_scene_creative", "Amy smiles."),
        ("director_technical_refinement", refinement(["00:00.000"], ["Hold a medium shot"])),
        ("director_scene_audit", audit()),
        ("director_audio", audio()),
    ])
    monkeypatch.setattr(minimax, "ask_llm", model)
    prepared, added = minimax.prepare_consolidated_segment_world_state(
        state, 1, "Amy smiles.", "", "Amy smiles.")
    assert not added
    payload = minimax.request_segment_llm(bundle_for(prepared), [], "test", {})
    assert calls == ["segment_preparation", "director_raw_scene_creative",
                     "director_technical_refinement", "director_scene_audit", "director_audio"]
    assert "At 00:00.000, [CAMERA: Hold a medium shot] Amy smiles." in payload["raw_scene"]
    assert payload["scene_audit"]["state_action_result"]["state_actions"] == []
    assert payload["request1_result"]["beat_complete"] is True


def test_refinement_only_changes_listed_pronouns_and_no_dialogue():
    scene = "Amy turns.\nShe says <d>She can stay.</d>."
    model, calls = fake_model([("director_technical_refinement",
        refinement(["00:00.000", "00:02.000"], ["", "Close-up"],
                   [{"line": 2, "pronoun": "She", "occurrence": 1, "name": "Amy"}]))])
    result = minimax.refine_consolidated_raw_scene(
        scene, "Amy speaks.", "<Subject 1> is Amy.", 8, llm_request=model)
    assert "Amy says <d>She can stay.</d>." in result
    assert len(calls) == 1


def test_refinement_rejects_dialogue_edit_with_one_retry():
    response = refinement(["00:00.000"], edits=[
        {"line": 1, "pronoun": "She", "occurrence": 1, "name": "Amy"}])
    model, calls = fake_model([("director_technical_refinement", response)] * 2)
    with pytest.raises(ValueError, match="dialogue"):
        minimax.refine_consolidated_raw_scene(
            "Amy says <d>She can stay.</d>.", "Amy speaks.",
            "<Subject 1> is Amy.", 8, llm_request=model)
    assert len(calls) == 2


def test_invalid_audit_does_not_commit_and_repairs_only_once(monkeypatch):
    state, _ = state_with_entities()
    rejected = audit(physical={"valid": False, "issue": "Impossible movement."})
    model, calls = fake_model([
        ("director_raw_scene_creative", "Amy smiles."),
        ("director_technical_refinement", refinement(["00:00.000"])),
        ("director_scene_audit", rejected),
        ("director_raw_scene_repair", "Amy smiles."),
        ("director_technical_refinement", refinement(["00:00.000"])),
        ("director_scene_audit", rejected),
    ])
    monkeypatch.setattr(minimax, "ask_llm", model)
    before = minimax.world_state_sha256(state)
    with pytest.raises(minimax.PipelineStageRetryError, match="one RAW repair exhausted"):
        minimax.request_segment_llm(bundle_for(state), [], "test", {})
    assert calls.count("director_raw_scene_repair") == 1
    assert minimax.world_state_sha256(state) == before


def test_event_dry_run_uses_current_opening_snapshot(monkeypatch):
    state, _ = state_with_entities()
    beat = "Amy steps onto polished table 3."
    raw = minimax._normalize_director_end_continuity_marker("At 00:00.000, " + beat)
    model, calls = fake_model([("director_scene_audit", audit([
        event("move", "Amy", "polished table 3", destination="Tavern", relation="onto", result="standing"),
    ]))])
    before = minimax.world_state_sha256(state)
    result = minimax.audit_consolidated_raw_scene(raw, bundle_for(state, beat), state,
        segment_number=1, timeline_duration=8, llm_request=model)
    assert result["state_action_result"]["state_actions"][0]["op"] == "set_support"
    assert result["state_action_result"]["opening_state_sha256"] == before
    assert minimax.world_state_sha256(state) == before
    assert len(calls) == 1


def test_no_music_uses_same_single_audio_call():
    model, calls = fake_model([("director_audio", audio(music=False))])
    result = minimax.request_consolidated_audio("At 00:00.000, Amy smiles.",
        {}, {"no_music": True}, llm_request=model)
    assert result["non_diegetic_music"] == "N/A"
    assert len(calls) == 1


def test_character_batch_distinguishes_entering_during_first_beat(tmp_path):
    canon = {"fields": ["name", "clothing"], "characters": [
        {"name": "Resident", "clothing": "unknown"}, {"name": "Visitor", "clothing": "unknown"},
        {"name": "Bystander", "clothing": "unknown"}]}
    model, calls = fake_model([("character_details", {"characters": [
        {"name": "Resident", "clothing": "Blue shirt.", "status": "present",
         "initial_state": "inside kitchen", "reason": "Already inside."},
        {"name": "Visitor", "clothing": "Green shirt.", "status": "absent",
         "initial_state": "", "reason": "Enters through the front door during beat one."},
        {"name": "Bystander", "clothing": "Coat.", "status": "unknown",
         "initial_state": "", "reason": "Not mentioned until later."},
    ]})])
    saved, dynamic, registered = minimax.extract_consolidated_character_details(
        canon, "Resident waits. Visitor comes through the front door.", "Same story",
        ["Resident waits. Visitor enters."], "<Subject 1> is Visitor.",
        path=str(tmp_path / "canon.json"), llm_request=model)
    assert [row["name"] for row in dynamic] == ["Resident"]
    assert registered == [{"name": "Visitor", "status": "absent", "initial_state": ""}]
    assert saved["characters"][0]["clothing"] == "Blue shirt"
    assert len(calls) == 1


def test_environment_architect_returns_existing_location_contract():
    model, calls = fake_model([("environment_architect", {
        "locations": {"overall_location": "Tavern", "starting_location": "Tavern"},
        "static_setting": {"setting_description": "Medieval tavern"},
        "spatial_refinement": "A medieval tavern with entrance to the east.",
        "structured_setting": {"location_state": {"location": {"name": "Tavern"},
            "anchors": [], "objects": []}, "text_description": "A medieval tavern."},
    })])
    result = minimax.extract_consolidated_environment("Amy lives in a medieval tavern.",
        llm_request=model)
    assert result["setting_description"] == "A medieval tavern."
    assert result["location_state"]["location"]["name"] == "Tavern"
    assert len(calls) == 1


def test_story_planning_has_one_audit_per_beat(tmp_path):
    story = "Amy opens the gate. Amy crosses the bridge."
    model, calls = fake_model([
        ("story_expansion", story),
        ("story_to_beats", {"beats": [
            {"beat_number": 1, "beat_text": "Amy opens the gate."},
            {"beat_number": 2, "beat_text": "Amy crosses the bridge."},
        ]}),
        ("beat_audit", {"story": VALID, "state": VALID, "coherence": VALID,
            "endpoint": {"status": "COMPLETE"}, "persistent_state": {"state_patch": {}}}),
        ("beat_audit", {"story": VALID, "state": VALID, "coherence": VALID,
            "endpoint": {"status": "COMPLETE"}, "persistent_state": {"state_patch": {}}}),
    ])
    result = minimax.generate_beats_via_story_expansion(story, 2,
        path=str(tmp_path / "beats.txt"), story_arc_path=str(tmp_path / "story_arc.json"),
        expanded_story_path=str(tmp_path / "expanded_story.txt"),
        llm_request=model, capture_accepted_state=True, duration_seconds=16)
    assert len(result) == 2
    assert calls == ["story_expansion", "story_to_beats", "beat_audit", "beat_audit"]


def test_preparation_registers_new_identity_before_held_prop():
    state, _ = state_with_entities(mug=False)
    beat = "Bartender1 hands the cleaning cloth to Amy."
    model, calls = fake_model([("segment_preparation", {
        "subjects": {"subjects": [
            {"name": "Bartender1", "physical_form": "humanoid", "gender": "unknown",
             "source_description": "Bartender1", "evidence": beat}
        ]},
        "wardrobes": [{"name": "Bartender1", "clothing": "Linen shirt, trousers, leather shoes"}],
        "props": {"props": [{
            "name": "cleaning cloth", "kind": "tool", "mobility": "movable",
            "initial_location": None, "initial_holder": "Bartender1", "support_name": None,
            "contents": [], "capabilities": {"container": "unknown", "consumable": "unknown",
                "openable": "unknown", "lockable": "unknown"}, "reason": "Handed to Amy.",
            "evidence": beat,
        }]},
    })])
    result, added = minimax.prepare_consolidated_segment_world_state(
        state, 1, beat, beat, beat, llm_request=model)
    assert added == ["Bartender1"]
    subject = next(row for row in result["subjects"].values() if row["name"] == "Bartender1")
    prop = next(row for row in result["props"].values() if row["name"] == "cleaning cloth")
    assert subject["presence"] == "unknown"
    assert prop["placement"]["subject_id"] == subject["id"]
    assert len(calls) == 1
