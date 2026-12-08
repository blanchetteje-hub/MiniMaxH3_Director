import json
import unittest
from unittest.mock import Mock

import director_h3 as director


BEAT = "Amy stands behind the bar and lines clay mugs beneath copper taps."
CHARACTERS = [{"name": "Amy", "age": 25, "gender": "female", "clothing": "linen blouse"}]
OPENING = [{"name": "Amy", "status": "present", "initial_state": "Behind the bar"}]
ENVIRONMENT = "A timber-framed tavern, clear aisle behind the bar."
REFERENCES = "<Subject 1> is Amy, referenced in <Picture 1>."


def response():
    return {
        "subject_definitions": "<Subject 1> is Amy, referenced in <Picture 1>.",
        "retention_analysis": "Keep Amy's appearance and the tavern layout consistent.",
        "detailed_description": ("[Shot 1] A medium shot of Amy standing behind the counter.\n"
                                 "At 00:00.500 seconds, Amy reaches for a clay mug.\n"
                                 "At 00:03.000 seconds, Amy sets it beneath the copper tap.\n"
                                 "At 00:08.000 seconds, Amy finishes lining up the mugs."),
        "overall_soundscape": "Quiet tavern ambience and clay mugs tapping the counter.",
        "non_diegetic_music": "None.",
    }


class DirectorH3Tests(unittest.TestCase):
    def test_one_call_full_h3(self):
        model = Mock(return_value=json.dumps(response()))
        result = director.direct(BEAT, 8, CHARACTERS, OPENING, ENVIRONMENT, REFERENCES,
                                 llm_request=model, no_music=True)
        model.assert_called_once()
        messages = model.call_args.args[0]
        self.assertIn(BEAT, messages[1]["content"])
        self.assertIn(ENVIRONMENT, messages[1]["content"])
        self.assertIn(REFERENCES, messages[1]["content"])
        self.assertEqual(model.call_args.kwargs["max_retries"], 1)
        self.assertEqual(model.call_args.kwargs["history_metadata"]["purpose"], director.PURPOSE)
        self.assertEqual(result, response())
        text = director.format_h3(result)
        self.assertEqual([line[:-1] for line in text.splitlines() if line[:-1] in director.FIELDS], list(director.FIELDS))
        self.assertIn("At 00:08.000 seconds", text)

    def test_invalid_output_stops_without_fallback(self):
        model = Mock(return_value='{"wrong": true}')
        with self.assertRaises(director.DirectorH3Error):
            director.direct(BEAT, 8, CHARACTERS, OPENING, ENVIRONMENT, REFERENCES, llm_request=model)
        model.assert_called_once()

    def test_bad_contract_rejected(self):
        for field, value in (
            ("detailed_description", "No shots"),
            ("detailed_description", response()["detailed_description"].replace("00:08.000", "00:09.000")),
            ("detailed_description", response()["detailed_description"].replace("00:03.000", "00:00.400")),
            ("subject_definitions", "<Subject 1> uses <Picture 9>."),
            ("non_diegetic_music", "Loud music"),
            ("retention_analysis", ""),
        ):
            raw = response()
            raw[field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                director.parse_result(raw, 8, REFERENCES, no_music=True)

    def test_unreferenced_character_names_allowed(self):
        raw = response()
        raw["subject_definitions"] = "Amy is a 25-year-old barkeep in a linen blouse."
        self.assertEqual(director.parse_result(raw, 8, ""), raw)


if __name__ == "__main__":
    unittest.main()
