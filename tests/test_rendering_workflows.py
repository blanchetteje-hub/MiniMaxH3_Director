import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

import director_sequence
import environment_initialization
from rendering import references, sequence
from rendering.workflows import bind, plan_jobs, split_prompt
from tests.test_director_h3 import response
from tests.test_environment_initialization import fixture
from tests.test_rendering_references import FakeBackend
from tests.test_rendering_sequence import Backend

PROMPT = """subject_definitions:
<Subject 1> is Amy, referenced in <Picture 3>.
<Subject 2> is Goblin.
retention_analysis:
Retain <Picture 3>.
detailed_description:
[Shot 1] Amy greets Goblin.
At 00:08.000 seconds, Amy smiles.
overall_soundscape:
Quiet.
non_diegetic_music:
None.
"""

def registry(_):
    return {1: {"name": "Amy", "picture_ids": [3]},
            2: {"name": "Goblin", "picture_ids": []}}

class WorkflowTests(unittest.TestCase):
    def test_overflow_subjects_keep_text_and_authored_images_get_slots(self):
        """<summary>Reserve authored images and keep excess subjects as text.</summary>"""
        cast = {f"actor{n}": {"name": f"Actor{n}"} for n in range(1, 12)}
        registry = {n: {"name": f"Actor{n}", "picture_ids": [7] if n == 11 else []}
                    for n in range(1, 12)}
        definitions = "\n".join(f"<Subject {n}> is Actor{n}. Wears a red coat."
                                for n in range(1, 12))
        definitions += "\n<Picture 7> depicts Actor11."
        prompt = PROMPT.replace(split_prompt(PROMPT)["subject_definitions"], definitions)
        prompt = prompt.replace("<Picture 3>", "<Picture 9>")
        bound, bindings = bind(prompt, cast, lambda _: registry,
                               pictures={9: {"name": "Picture 9"}})
        self.assertEqual([b["picture_number"] for b in bindings], list(range(1, 10)))
        self.assertEqual([b["subject_id"] for b in bindings], [1, 2, 3, 4, 5, 6, 7, 11, None])
        self.assertIn("<Subject 8> is Actor8. Wears a red coat.", bound)
        self.assertIn("<Subject 10> is Actor10. Wears a red coat.", bound)
        self.assertIn("<Picture 8> depicts Actor11.", bound)
        self.assertNotIn("<Picture 10>", bound)

    def test_location_changes_cut_and_return_reuses_orbit(self):
        """<summary>Verify orbit descriptions, reuse, and guide wiring across cuts.</summary>"""
        with TemporaryDirectory() as directory:
            root = Path(directory)
            wire = fixture()
            opening = wire["name"]
            wire["backgrounds"] = [f"{opening} | Timber room with a long counter.",
                                   "Courtyard | Stone paving around a dry well."]
            wire["beat_backgrounds"] = [opening, opening, "Courtyard", opening]
            beats = ["Open the tavern.", "Cross the tavern.", "Enter the courtyard.", "Return inside."]
            environment = environment_initialization.initialize(
                "Visit the courtyard.", "Leave the tavern and return.", beats,
                llm_request=Mock(return_value=wire), path=root/"environment.json")
            cast = {"characters": [], "opening_presence": []}
            accepted = {"valid": True, "issues": [], "continuity": {}}
            model = Mock(side_effect=[response(), accepted] * len(beats))
            director = root/"director"
            director_sequence.run(beats, cast, environment, "", 8, director,
                                  llm_request=model, visual_style="cinematic", no_music=True)
            for number, background in enumerate(wire["beat_backgrounds"]):
                content = model.call_args_list[2*number].args[0][1]["content"]
                self.assertIn(f"{background} | ", content)
            self.assertIn("hard cut", model.call_args_list[4].args[0][1]["content"])

            plan = references.plan(cast, environment, visual_style="cinematic",
                                   megapixels=0.2, steps=4, seed=1)
            assets = root/"references"
            backend = FakeBackend()
            references.execute(plan, assets, backend)
            references.execute(plan, assets, backend)
            self.assertEqual(backend.calls, [opening, "Courtyard"])
            for job, description in zip(plan["jobs"], wire["backgrounds"]):
                self.assertEqual((assets/(job["id"] + ".mp4")).read_text(), description)
            package = plan_jobs(director, assets/"manifest.json", duration=8, megapixels=0.2,
                                steps=4, seed=1, loras=[], parse_registry=lambda _: {},
                                expected_count=4, workflow_signatures={"initial": "i", "append": "a"})
            jobs = package["jobs"]
            self.assertEqual([job["location"]["name"] for job in jobs], wire["beat_backgrounds"])
            self.assertEqual(jobs[0]["location"]["id"], jobs[3]["location"]["id"])
            self.assertEqual([job["conditioning_mode"] for job in jobs],
                             ["initial", "append", "initial", "initial"])
            renderer = Backend()
            sequence.run(package, root/"segments", renderer)
            self.assertEqual([path.name if path else None for path in renderer.predecessors],
                             [None, "segment_001.mp4", None, None])

    def test_dense_bindings_and_unchanged_actions(self):
        prompt, bindings = bind(PROMPT, {"amy": {"name":"Amy"}, "goblin": {"name":"Goblin"}}, registry)
        self.assertEqual([x["picture_number"] for x in bindings], [1,2])
        self.assertNotIn("<Picture 3>", prompt)
        self.assertIn("<Video 1>", prompt)
        self.assertEqual(split_prompt(prompt)["detailed_description"],
                         split_prompt(PROMPT)["detailed_description"])

    def test_unknown_media_rejected(self):
        with self.assertRaises(ValueError):
            bind(PROMPT.replace("Quiet.", "<Picture 99>"), {"amy":{"name":"Amy"}, "goblin":{"name":"Goblin"}}, registry)

    def test_missing_reference_rejected(self):
        with self.assertRaises(ValueError):
            bind(PROMPT, {"amy":{"name":"Amy"}}, registry)


    def test_both_builders_receive_job_quality(self):
        from unittest.mock import Mock, patch
        from rendering.workflows import materialize
        from rendering.references import digest
        for mode in ("initial", "append"):
            with self.subTest(mode=mode):
                engine = Mock()
                engine.load_workflow.return_value = {}
                engine.find_workflow_node.side_effect = [
                    ("q", {"inputs": {"value": 0.2}}),
                    ("p", {"inputs": {"text": PROMPT}}),
                ]
                job = dict(conditioning_mode=mode, workflow_sha256=digest({}),
                           location={"path":"location.mp4"}, pictures=[], steps=6,
                           loras=[], seed=1, segment=1, duration=8,
                           megapixels=0.2, h3_prompt=PROMPT)
                job = dict(id=digest(job), **job)
                with patch("rendering.workflows.verify_asset"):
                    materialize(job, engine, previous_video="previous.mp4" if mode=="append" else None)
                if mode == "append":
                    self.assertEqual(engine.prepare_append_workflow.call_args.kwargs["megapixels"], 0.2)
                else:
                    self.assertEqual(engine.prepare_initial_workflow.call_args.args[1], 0.2)
