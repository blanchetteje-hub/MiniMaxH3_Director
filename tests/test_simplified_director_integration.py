"""Exercise the new Director entry point without local inference or rendering."""
import unittest
from unittest.mock import patch
import minimax


class SimplifiedDirectorIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.opening = {"characters": {"Alex": {"presence": "present"}},
                        "objects": {}, "environment_changes": {}}
        self.bundle = {
            "segment": 2, "current_beat_text": "Alex sits.", "current_duration": 8,
            "conditioning_mode": "continuation", "simple_continuity": self.opening,
            "director_characters": [{"name": "Alex"}],
            "subject_definitions": "<Subject 1> is Alex.",
            "static_setting_description": "A room.",
        }
        self.candidate = {
            "subject_definitions": "<Subject 1> is Alex.",
            "retention_analysis": "Preserve Alex's appearance.",
            "detailed_description": "[Shot 1] Alex stands.\nAt 00:08.000 seconds, Alex sits.",
            "overall_soundscape": "Quiet.", "non_diegetic_music": "None.",
        }
        self.report = {
            "valid": True, "issues": [], "continuity": {},
            "closing_state": self.opening, "warnings": ["Ignored malformed object."],
        }

    @patch("director_h3_validation.validate")
    @patch("director_h3.direct")
    def test_warning_does_not_retry_and_render_timeline_is_shifted(self, direct, validate):
        direct.return_value = self.candidate
        validate.return_value = self.report
        result = minimax.request_segment_llm(self.bundle, ["Alex stands.", "Alex sits."], "test", {})
        direct.assert_called_once()
        validate.assert_called_once()
        self.assertEqual(result["simple_continuity_closing"], self.opening)
        self.assertNotIn("state_action_result", result["scene_audit"])
        expected = minimax._shift_continuation_timestamps_for_guide("At 00:08.000, Alex sits.")
        self.assertIn(expected, result["llm_result"]["detailed_description"])
        self.assertNotIn("seconds,", result["llm_result"]["detailed_description"])

    @patch("director_h3_validation.validate")
    @patch("director_h3.direct")
    def test_cinematic_rejection_feeds_back(self, direct, validate):
        direct.return_value = self.candidate
        validate.side_effect = [
            {"valid": False, "issues": [{"type": "beat_execution", "evidence": "Missing chair",
                                         "correction": "Show Alex sitting on the chair"}]},
            self.report,
        ]
        minimax.request_segment_llm(self.bundle, ["Alex stands.", "Alex sits."], "test", {})
        self.assertEqual(direct.call_count, 2)
        self.assertIn("Show Alex sitting on the chair", direct.call_args.kwargs["feedback"])

    @patch("director_h3_validation.validate", side_effect=ValueError("Malformed verdict"))
    @patch("director_h3.direct")
    def test_missing_verdict_stops_without_regeneration(self, direct, validate):
        direct.return_value = self.candidate
        with self.assertRaises(minimax.PlanningError):
            minimax.request_segment_llm(self.bundle, ["Alex stands.", "Alex sits."], "test", {})
        direct.assert_called_once()


if __name__ == "__main__":
    unittest.main()
