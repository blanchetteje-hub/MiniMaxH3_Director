"""Versioned qualification inputs and production CLI arguments."""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HERE = Path(__file__).resolve().parent
MANIFEST = HERE / "suite.json"
EMPTY = HERE / "fixtures" / "empty.txt"


def load_suite():
    data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    if data.get("version") != 1:
        raise ValueError("Unsupported qualification suite version")
    cases = {}
    for entry in data["cases"]:
        case = {**data["defaults"], **entry}
        name = case["id"]
        if not re.fullmatch(r"Q[1-5]", name) or name in cases:
            raise ValueError("Invalid or duplicate qualification case")
        if case["count"] < 2 or case["duration"] <= 0 or not case["subjects"]:
            raise ValueError(f"Invalid qualification input: {name}")
        for image in case["images"]:
            path = (HERE / image["file"]).resolve()
            if not path.is_relative_to(HERE / "fixtures") or not path.is_file():
                raise ValueError(f"Missing or invalid qualification image: {name}")
        cases[name] = case
    if set(cases) != {"Q1", "Q2", "Q3", "Q4", "Q5"}:
        raise ValueError("Expected exactly the five permanent qualification cases")
    if cases["Q5"]["duration"] * cases["Q5"]["count"] != 60:
        raise ValueError("Q5 must remain a sixty-second production")
    return cases


def subject_text(case):
    return "\n".join(f"<Subject {i}> is {text}" for i, text in enumerate(case["subjects"], 1))


def production_args(case, runs):
    args = [str(case["duration"]), str(case["count"]), str(case["megapixels"]),
            "--new", "--run-dir", str(Path(runs).resolve()), "--story", case["story"],
            "--seed", str(case["seed"]), "--steps", str(case["steps"]),
            "--visual-style", case["visual_style"]]
    if case["no_music"]:
        args.append("--no-music")
    for i, subject in enumerate(case["subjects"], 1):
        args.extend([f"--subject{i}", subject])
    for image in case["images"]:
        args.extend([f"--image{image['picture']}", str((HERE / image["file"]).resolve())])
    return args
