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
        self.assertEqual(result, {"subject_definitions": REFERENCES, **response()})
        text = director.format_h3(result)
        self.assertEqual([line[:-1] for line in text.splitlines() if line[:-1] in director.FIELDS], list(director.FIELDS))
        self.assertIn("At 00:08.000 seconds", text)

    def test_timed_action_punctuation_normalized_without_another_call(self):
        for prefix in ("At 00:00.500 seconds ", "At 00:00.500 seconds: ",
                       "At 00:00.500 seconds; ", "  at 00:00.500 seconds ,  "):
            with self.subTest(prefix=prefix):
                raw = response()
                raw["detailed_description"] = raw["detailed_description"].replace(
                    "At 00:00.500 seconds, ", prefix)
                model = Mock(return_value=json.dumps(raw))
                result = director.direct(BEAT, 8, CHARACTERS, OPENING, ENVIRONMENT,
                                         REFERENCES, llm_request=model, no_music=True)
                self.assertEqual(result, {"subject_definitions": REFERENCES, **response()})
                model.assert_called_once()

    def test_normalization_does_not_repair_invalid_timing_or_missing_action(self):
        for line in ("At 00:60.500 seconds Amy reaches.",
                     "At 00:00.500 seconds,",
                     "At 00:00.500 seconds ;",
                     "At 00:04.500 seconds Amy reaches.",
                     "At 00:00.500 seconds"):
            with self.subTest(line=line):
                raw = response()
                raw["detailed_description"] = raw["detailed_description"].replace(
                    "At 00:00.500 seconds, Amy reaches for a clay mug.", line)
                with self.assertRaises(ValueError):
                    director.parse_result(raw, 8, REFERENCES)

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
            ("retention_analysis", "<Subject 1> uses <Picture 9>."),
            ("non_diegetic_music", "Loud music"),
            ("retention_analysis", ""),
        ):
            raw = response()
            raw[field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                director.parse_result(raw, 8, REFERENCES, no_music=True)

    def test_unreferenced_character_names_allowed(self):
        text = director.build_subject_definitions(CHARACTERS, "", response()["detailed_description"])
        self.assertIn("<Subject 1> is Amy.", text)
        self.assertIn("linen blouse", text)
        self.assertNotIn("<Picture", text)

    def test_deterministic_visibility_and_media_bindings(self):
        characters = CHARACTERS + [
            {"name": "Faun Patron", "age": 32, "gender": "female", "clothing": "green tunic"},
            {"name": "Troll Patron", "age": 50, "gender": "female", "clothing": "wool cloak"},
        ]
        references = REFERENCES + "\n<Subject 2> is Faun Patron, referenced in <Picture 2>.\n<Picture 3> references the tavern."
        text = director.build_subject_definitions(characters, references,
            '[Shot 1] Amy wipes the counter. Amy says, "Faun Patron." Troll Patron approaches.')
        self.assertIn(REFERENCES, text)
        self.assertNotIn("<Subject 2>", text)
        self.assertNotIn("<Picture 2>", text)
        self.assertIn("<Picture 3> references the tavern.", text)
        self.assertIn("<Subject 3> is Troll Patron.", text)
        self.assertEqual(text, director.build_subject_definitions(characters, references,
            '[Shot 1] Amy wipes the counter. Amy says, "Faun Patron." Troll Patron approaches.'))

    def test_model_cannot_supply_subject_definitions(self):
        raw = {"subject_definitions": REFERENCES, **response()}
        with self.assertRaises(ValueError):
            director.parse_result(raw, 8, REFERENCES)


if __name__ == "__main__":
    unittest.main()


def test_picture_only_reference_preserves_owner():
    result = director.build_subject_definitions(CHARACTERS, REFERENCES,
        "[Shot 1] The camera frames <Picture 1> as she reaches forward.")
    assert result == REFERENCES


def test_reference_in_retention_preserves_owner_before_validation():
    raw = response()
    raw["detailed_description"] = raw["detailed_description"].replace("Amy", "She")
    raw["retention_analysis"] = "Preserve identity from <Picture 1>."
    model = Mock(return_value=json.dumps(raw))
    result = director.direct(BEAT, 8, CHARACTERS, OPENING, ENVIRONMENT, REFERENCES,
                             llm_request=model, no_music=True)
    assert result["subject_definitions"] == REFERENCES


def test_unowned_picture_fails_at_director_boundary():
    raw = response()
    raw["retention_analysis"] = "Preserve <Picture 2>."
    model = Mock(return_value=json.dumps(raw))
    with unittest.TestCase().assertRaisesRegex(director.DirectorH3Error, "exactly one authored Subject owner"):
        director.direct(BEAT, 8, CHARACTERS, OPENING, ENVIRONMENT,
                        REFERENCES + "\n<Picture 2> references the tavern.", llm_request=model, no_music=True)
