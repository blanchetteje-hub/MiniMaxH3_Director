import copy
import json
import unittest
from unittest.mock import Mock

import director_h3_validation as d3

CHARACTERS = {
    "characters": [{"name": "Amy", "gender": "female"}, {"name": "Guest", "gender": "male"}],
    "opening_presence": [
        {"name": "Amy", "status": "present", "initial_state": "Behind the bar."},
        {"name": "Guest", "status": "absent", "initial_state": ""},
    ],
}
ENVIRONMENT = {
    "starting_location": "Tavern", "setting_description": "A tavern.",
    "location_state": {"location": {"name": "Tavern"}, "anchors": [
        {"name": "counter", "world_state_role": "fixture_support", "mobility": "fixed"},
    ]},
}
CANDIDATE = "subject_definitions:\nAmy\n\ndetailed_description:\n[Shot 1] Amy stands.\n\noverall_soundscape:\nQuiet."
VALID = {"valid": True, "issues": [], "state_actions": []}
REJECT = {"valid": False, "issues": [{"type": "beat_execution", "evidence": "Missing dialogue",
                                        "correction": "Include the dialogue"}], "state_actions": []}


class ValidationTests(unittest.TestCase):
    def setUp(self):
        self.state = d3.seed_calibration_state(CHARACTERS, ENVIRONMENT)
        self.before = copy.deepcopy(self.state)

    def run_validation(self, response):
        model = Mock(return_value=json.dumps(response))
        report = d3.validate("Amy stands.", "Guest enters.", CHARACTERS["characters"],
                             "Amy: Picture 1", self.state, ENVIRONMENT["setting_description"],
                             CANDIDATE, llm_request=model)
        model.assert_called_once()
        self.assertEqual(model.call_args.kwargs["max_retries"], 1)
        self.assertEqual(model.call_args.kwargs["history_metadata"]["purpose"], d3.PURPOSE)
        self.assertIn(CANDIDATE, model.call_args.args[0][1]["content"])
        self.assertEqual(self.state, self.before)
        return report

    def test_accepted(self):
        self.assertTrue(self.run_validation(VALID)["dry_run"]["accepted"])

    def test_rejected(self):
        self.assertIsNone(self.run_validation(REJECT)["dry_run"])

    def test_reducer_rejects_unregistered_name(self):
        report = self.run_validation({**VALID, "state_actions": [
            {"action_id": "1", "op": "enter", "subject_id": "Stranger", "location_id": "Tavern"}
        ]})
        self.assertFalse(report["dry_run"]["accepted"])

    def test_reducer_resolves_valid_action_without_commit(self):
        report = self.run_validation({**VALID, "state_actions": [
            {"action_id": "1", "op": "enter", "subject_id": "Guest", "location_id": "Tavern"}
        ]})
        self.assertTrue(report["dry_run"]["accepted"])
        self.assertNotEqual(report["dry_run"]["resolved_actions"][0]["subject_id"], "Guest")

    def test_seed(self):
        subjects = {s["name"]: s for s in self.state["subjects"].values()}
        self.assertEqual(subjects["Guest"]["presence"], "absent")
        self.assertEqual(subjects["Amy"]["provenance"]["presence"]["initial_state"], "Behind the bar.")

    def test_compact_prompt_keeps_state_and_output_contract(self):
        messages, contract = d3.build_messages("Amy stands.", "Guest enters.", CHARACTERS["characters"],
                                                "Amy: Picture 1", self.state, "A tavern.", CANDIDATE)
        request = messages[1]["content"]
        self.assertIn('"initial_state":"Behind the bar."', request)
        self.assertIn('"presence":"absent"', request)
        self.assertIn("retrieve_prop(", request)
        self.assertNotIn("provenance", request)
        self.assertNotIn("schema_version", request)
        self.assertTrue(request.endswith("Do not summarize in natural language."))
        self.assertIn("counter", contract["name_resolution"]["support"])

    def test_prose_response_rejected(self):
        with self.assertRaises(ValueError):
            d3.parse_result("Valid — no consequential defects.")

    def test_invalid_response(self):
        for result in ({**VALID, "issues": REJECT["issues"]}, {**REJECT, "state_actions": [{}]},
                       {**VALID, "valid": "true"}, {**VALID, "extra": 1}):
            with self.subTest(result=result), self.assertRaises(ValueError):
                d3.parse_result(result)


if __name__ == "__main__":
    unittest.main()
