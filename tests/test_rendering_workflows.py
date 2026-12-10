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
