"""One-time relocation of legacy root-level project data into data/."""
import json
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]

# Derived checkpoints and standalone diagnostic artifacts are not settings paths.
EXTRA_FILES = (
    "beats.txt.planning.json",
    "expanded_story.txt.planning.json",
    "story_arc.json.sha256",
    "beat_validation_state.json",
    "canonical_state.txt",
    "character_initialization_test.json",
    "beat_plan_test.json",
    "append_system_prompts.txt",
)


def migrate_data(root: Path) -> list[str]:
    """Move known persistent files, refusing to overwrite existing data."""
    root = Path(root)
    config = json.loads((root / "settings.json").read_text(encoding="utf-8"))
    names = {
        Path(value).name
        for value in config["paths"].values()
        if isinstance(value, str) and Path(value).parent == Path("data")
    }
    names.update(EXTRA_FILES)
    data = root / "data"
    data.mkdir(exist_ok=True)
    sources = [root / name for name in sorted(names) if (root / name).is_file()]
    conflicts = [source.name for source in sources if (data / source.name).exists() or (data / source.name).is_symlink()]
    if conflicts:
        raise FileExistsError(
            "Migration stopped; both root and data/ contain: " + ", ".join(conflicts)
            + ". Resolve these conflicts before proceeding. No files were moved."
        )
    for source in sources:
        source.rename(data / source.name)
    return [source.name for source in sources]


if __name__ == "__main__":
    try:
        moved = migrate_data(PROJECT_ROOT)
    except (OSError, ValueError) as error:
        raise SystemExit(str(error))
    if moved:
        for filename in moved:
            print(f"Moved {filename} -> data/{filename}")
    else:
        print("No legacy data files to migrate.")
