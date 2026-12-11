"""Persistent data relocation without contacting any runtime services."""
import json
from pathlib import Path

import pytest

import minimax
import desktop_app
from tools.migrate_data import migrate_data


def test_runtime_and_desktop_share_persistent_data_paths():
    root = Path(minimax.SCRIPT_DIR)
    paths = minimax.SETTINGS["paths"]
    for key, name in (
        ("STORY_FILE", "story.txt"), ("BEATS_FILE", "beats.txt"),
        ("SUBJECT_DEFINITIONS_FILE", "subjects.txt"),
        ("STORY_ARC_FILE", "story_arc.json"),
        ("CANONICAL_DATA_FILE", "canonical_data.txt"),
        ("CHARACTER_CANON_FILE", "character_canon.json"),
        ("EXPANDED_STORY_FILE", "expanded_story.txt"),
        ("GENERATED_PROMPTS_FILE", "generated_prompts.txt"),
        ("GENERATION_STATE_FILE", "generation_state.json"),
        ("ADDITIONAL_STATES_FILE", "additional_states.txt"),
        ("APPEND_SYSTEM_PROMPT_FILE", "append_system_prompt.txt"),
        ("PHRASE_EXCLUSIONS_FILE", "phrase_exclusions.txt"),
    ):
        assert paths[key] == f"data/{name}"
        assert Path(getattr(minimax, key)) == root / "data" / name
    assert Path(minimax.get_beat_validation_state_path(minimax.BEATS_FILE)).parent == root / "data"
    for key in ("story", "beats", "subjects", "canonical_data", "generated_prompts",
                "generation_state", "story_arc", "phrase_exclusions"):
        assert desktop_app.FILE_DEFINITIONS[key][1].parent == root / "data"


def test_migration_moves_only_known_data_and_preserves_sidecars(tmp_path):
    (tmp_path / "settings.json").write_text(json.dumps(minimax.SETTINGS), encoding="utf-8")
    filenames = ("story.txt", "subjects.txt", "beats.txt", "beats.txt.planning.json",
                 "expanded_story.txt.planning.json", "story_arc.json.sha256")
    for name in (*filenames, "console_logs.txt", "other.txt"):
        (tmp_path / name).write_text(name, encoding="utf-8")
    assert set(migrate_data(tmp_path)) == set(filenames)
    for name in filenames:
        assert not (tmp_path / name).exists()
        assert (tmp_path / "data" / name).read_text(encoding="utf-8") == name
    assert (tmp_path / "console_logs.txt").is_file()
    assert (tmp_path / "other.txt").is_file()
    assert migrate_data(tmp_path) == []


def test_migration_conflict_aborts_before_moving_any_files(tmp_path):
    (tmp_path / "settings.json").write_text(json.dumps(minimax.SETTINGS), encoding="utf-8")
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "story.txt").write_text("new", encoding="utf-8")
    (tmp_path / "story.txt").write_text("old", encoding="utf-8")
    (tmp_path / "beats.txt").write_text("old beats", encoding="utf-8")
    with pytest.raises(FileExistsError, match="story.txt"):
        migrate_data(tmp_path)
    assert (tmp_path / "story.txt").read_text() == "old"
    assert (tmp_path / "data" / "story.txt").read_text() == "new"
    assert (tmp_path / "beats.txt").read_text() == "old beats"
    assert not (tmp_path / "data" / "beats.txt").exists()
