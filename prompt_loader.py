"""Read role-separated prompt files and substitute explicitly supplied context."""

from functools import lru_cache
from pathlib import Path
import re

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"
_SLOT = re.compile(r"\{\{([A-Z][A-Z0-9_]*)\}\}")


@lru_cache(maxsize=None)
def load_prompt(name):
    """Return the system and user templates, preserving their exact whitespace."""
    path = PROMPTS_DIR / (name + ".txt")
    raw = path.read_text(encoding="utf-8")
    prefix = "=== SYSTEM ===\n"
    separator = "\n=== USER ===\n"
    if not raw.startswith(prefix) or separator not in raw:
        raise ValueError(f"Invalid prompt file: {path}")
    system, user = raw[len(prefix):].split(separator, 1)
    if not user.endswith("\n"):
        raise ValueError(f"Missing closing newline in prompt file: {path}")
    return {"system": system, "user": user[:-1]}


def render_prompt(name, role, **context):
    """Substitute once; inserted data is never evaluated as a template."""
    template = load_prompt(name)[role]
    expected = set(_SLOT.findall(template))
    if expected != set(context):
        raise ValueError(f"{name}/{role}: expected {sorted(expected)}, got {sorted(context)}")
    return _SLOT.sub(lambda match: context[match.group(1)], template)
