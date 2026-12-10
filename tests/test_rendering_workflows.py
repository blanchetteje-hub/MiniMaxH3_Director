import unittest
from rendering.workflows import bind, split_prompt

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
