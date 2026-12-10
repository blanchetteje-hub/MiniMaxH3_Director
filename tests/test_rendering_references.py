import tempfile
import unittest
from pathlib import Path

from rendering.references import plan, execute

CAST = {"characters": [{"name": "Alex", "age": 30, "gender": "male",
                         "clothing": "linen coat", "hair": "black"}]}
ENV = {"starting_location": "Workshop", "setting_description": "Stone workshop by daylight."}


class FakeBackend:
    def __init__(self, fail=None):
        self.calls = []
        self.fail = fail

    def render(self, job, path):
        self.calls.append(job["name"])
        if job["name"] == self.fail:
            raise RuntimeError("test render failure")
        path.write_bytes(job["description"].encode())

    def verify(self, job, path):
        if not path.read_bytes():
            raise ValueError("empty")


def make_plan(**kwargs):
    return plan(CAST, ENV, **({"visual_style": "cinematic", "megapixels": 0.5,
                              "steps": 6, "seed": 1} | kwargs))


class ReferenceTests(unittest.TestCase):
    def test_plan_is_stable_and_preserves_canon(self):
        self.assertEqual(make_plan(), make_plan())
        jobs = make_plan()["jobs"]
        self.assertEqual([j["kind"] for j in jobs], ["location", "character"])
        self.assertIn("hair: black", jobs[1]["description"])
        self.assertNotIn("picture_number", jobs[1])

    def test_resume_without_repeating_completed_reference(self):
        with tempfile.TemporaryDirectory() as directory:
            backend = FakeBackend(fail="Alex")
            with self.assertRaises(RuntimeError):
                execute(make_plan(), directory, backend)
            second = FakeBackend()
            manifest = execute(make_plan(), directory, second)
            self.assertEqual(second.calls, ["Alex"])
            self.assertEqual(len(manifest["assets"]), 2)
            third = FakeBackend()
            execute(make_plan(), directory, third)
            self.assertEqual(third.calls, [])

    def test_changed_input_or_asset_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            manifest = execute(make_plan(), directory, FakeBackend())
            with self.assertRaises(ValueError):
                execute(make_plan(seed=2), directory, FakeBackend())
            asset = next(iter(manifest["assets"].values()))
            (Path(directory) / asset["file"]).write_bytes(b"changed")
            with self.assertRaises(ValueError):
                execute(make_plan(), directory, FakeBackend())

    def test_authored_identity_is_not_a_render_slot(self):
        source = {"image_name": "alex.png", "path": "/input/alex.png", "sha256": "abc"}
        job = make_plan(authored={"Alex": [source]})["jobs"][1]
        self.assertEqual(job["identity_sources"], [source])
        with self.assertRaises(ValueError):
            make_plan(authored={"Alex": [source, source]})
