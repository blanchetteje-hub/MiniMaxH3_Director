"""Independent P4 contract tests. No running model or ComfyUI required."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from character_initialization import (
    CharacterInitializationError, build_messages, initialize, parse_result,
)


def character(name="Mara", status="present", initial_state="At the counter"):
    return {
        "name": name, "age": 32, "gender": "female", "clothing": "Blue coat.",
        "other_facts": {"hair color": "black"},
        "status": status, "initial_state": initial_state, "reason": "Opening scene evidence.",
    }


class CharacterInitializationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "canon.json"
        self.context = {
            "story": "Mara is at the counter. Lee enters.",
            "expanded_story": "Mara waits at the counter. Lee enters the room.",
            "beats": ["Mara waits at the counter as Lee enters."],
            "subject_definitions": "<Subject 1> is Lee.",
            "canonical_data": "Mara has black hair.",
            "authored_names": ("Lee",),
        }

    def run_stage(self, reply, **kwargs):
        request = Mock(return_value=reply)
        result = initialize(**{**self.context, **kwargs}, llm_request=request, path=self.path)
        return result, request

    def test_one_call_and_projections(self):
        reply = {"characters": [character(), character("Lee", "absent", "")]}
        (canon, present, registered), request = self.run_stage(json.dumps(reply))
        request.assert_called_once()
        self.assertEqual(request.call_args.kwargs["history_metadata"]["purpose"], "character_initialization")
        self.assertEqual(request.call_args.kwargs["max_retries"], 1)
        self.assertTrue(request.call_args.kwargs["complete_prompt"])
        self.assertIsNone(request.call_args.kwargs["response_format"])
        self.assertEqual(request.call_args.args[0], build_messages(**{
            key: value for key, value in self.context.items() if key != "authored_names"
        }))
        self.assertEqual(canon["characters"][0]["clothing"], "Blue coat")
        self.assertEqual(canon["characters"][0]["age"], 32)
        self.assertEqual(canon["characters"][0]["hair_color"], "black")
        self.assertEqual(present[0]["name"], "Mara")
        self.assertEqual(registered, [{"name": "Lee", "status": "absent", "initial_state": ""}])
        self.assertEqual(json.loads(self.path.read_text()), canon)
        (reused, *_), second = self.run_stage(None)
        second.assert_not_called()
        self.assertEqual(reused, canon)

    def test_cache_invalidated_by_beats_and_explicit_new(self):
        response = {"characters": [character("Lee", "unknown", "")]}
        self.run_stage(response)
        _, request = self.run_stage(response, beats=["Mara opens the door."])
        request.assert_called_once()
        _, request = self.run_stage(response, beats=["Mara opens the door."], reuse_saved=False)
        request.assert_called_once()

    def test_failure_is_single_attempt_and_keeps_prior_artifact(self):
        valid = {"characters": [character("Lee", "unknown", "")]}
        self.run_stage(valid)
        before = self.path.read_bytes()
        request = Mock(return_value='{"characters": [')
        with self.assertRaises(CharacterInitializationError):
            initialize(**self.context, llm_request=request, path=self.path, reuse_saved=False)
        request.assert_called_once()
        self.assertEqual(before, self.path.read_bytes())

    def test_empty_cast_allowed_and_missing_authored_subject_rejected(self):
        self.assertEqual(parse_result({"characters": []})["characters"], [])
        with self.assertRaisesRegex(ValueError, "Missing authored Subjects"):
            parse_result({"characters": []}, ("Lee",))

    def test_invalid_records(self):
        base = character()
        for invalid in (
            {**base, "unexpected": True},
            {**base, "age": "32"},
            {**base, "age": "adult by species standards"},
            {**base, "age": "unknown"},
            {**base, "age": -1},
            {**base, "age": True},
            {**base, "age": 32.5},
            {**base, "gender": "unknown"},
            {**base, "clothing": "unspecified"},
            {**base, "other_facts": []},
            {**base, "other_facts": {}},
            {**base, "other_facts": [{"field": "hair color", "value": "black"}]},
            {**base, "other_facts": {"skin": "unknown"}},
            {**base, "other_facts": {"hair": {"color": "black"}}},
            {**base, "other_facts": {"hair color": "black", "hair_color": "brown"}},
            {**base, "initial_state": ""},
            {**base, "status": "absent"},
            {**base, "status": "maybe"},
            {**base, "other_facts": {"age": "30"}},
            {**base, "reason": None},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                parse_result({"characters": [invalid]})
        with self.assertRaisesRegex(ValueError, "Duplicate character"):
            parse_result({"characters": [base, copy.deepcopy(base)]})
        with self.assertRaisesRegex(ValueError, "exact authored name"):
            parse_result({"characters": [base]}, ("mara",))
        with self.assertRaisesRegex(ValueError, "Duplicate JSON key"):
            parse_result('{"characters": [], "characters": []}')
        with self.assertRaises(ValueError):
            parse_result("Here is the JSON: {\"characters\": []}")

    def test_empty_diagnostic_reason_is_valid(self):
        row = {**character(), "reason": ""}
        result = parse_result({"characters": [row]})
        self.assertEqual(result["opening_presence"][0]["reason"], "")
        self.assertEqual(result["opening_presence"][0]["status"], "present")
        self.assertEqual(result["opening_presence"][0]["initial_state"], "At the counter")

    def test_fact_arrays_normalize_and_round_trip_checkpoint(self):
        row = character("Lee", "absent", "")
        row["other_facts"]["distinguishing_features"] = ["scar across knuckle", "flour-dusted cuffs"]
        (canon, *_), request = self.run_stage({"characters": [row]})
        request.assert_called_once()
        self.assertEqual(canon["characters"][0]["distinguishing_features"],
                         "scar across knuckle; flour-dusted cuffs")
        (reused, *_), second = self.run_stage(None)
        second.assert_not_called()
        self.assertEqual(reused, canon)

    def test_invalid_fact_arrays_are_rejected(self):
        for value in ([], [""], [1], [None], [["nested"]], [{"feature": "scar"}]):
            row = character()
            row["other_facts"]["distinguishing_features"] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_result({"characters": [row]})

    def test_dictionary_preserves_fields_and_rejects_duplicate_keys(self):
        base = {**character(), "other_facts": {"hair color": "black", "species": "human"}}
        parsed = parse_result({"characters": [base]})
        self.assertEqual(parsed["characters"][0]["species"], "human")
        self.assertEqual(parsed["characters"][0]["hair_color"], "black")
        self.assertEqual(parsed["fields"], ["age", "clothing", "gender", "hair_color", "species"])
        raw = json.dumps({"characters": [base]}).replace('"species": "human"', '"species": "human", "species": "elf"')
        with self.assertRaisesRegex(ValueError, "Duplicate JSON key"):
            parse_result(raw)

    def test_exact_ages_allow_long_lived_and_newborn_characters(self):
        for age in (0, 350, 12000):
            base = {**character(), "age": age}
            self.assertEqual(parse_result({"characters": [base]})["characters"][0]["age"], age)

    def test_template_uses_runtime_data_without_recursive_interpretation(self):
        messages = build_messages("Literal {{SUBJECTS}}", "expanded", ["first"], "subject", "canon")
        self.assertEqual([m["role"] for m in messages], ["system", "user"])
        self.assertIn("Literal {{SUBJECTS}}", messages[1]["content"])
        self.assertIn('"characters"', messages[0]["content"])
        self.assertIn('"initial_state"', messages[0]["content"])
        self.assertIn('"other_facts": {', messages[0]["content"])
        self.assertIn("Later mention alone is not proof of absence", messages[0]["content"])
        self.assertIn('Default to "female" only when gender cannot be determined', messages[0]["content"])
        self.assertIn("including the expanded story and beats", messages[0]["content"])
        self.assertIn("BEFORE any action in Beat 1 occurs", messages[0]["content"])
        self.assertIn("initial_state or clothing", messages[0]["content"])
        self.assertIn("during Beat 1 or any later beat", messages[0]["content"])
        self.assertIn("complete, valid JSON", messages[1]["content"])

    def test_matching_corrupt_cache_fails_without_inference(self):
        valid = {"characters": [character("Lee", "unknown", "")]}
        self.run_stage(valid)
        artifact = json.loads(self.path.read_text())
        artifact["opening_presence"].clear()
        self.path.write_text(json.dumps(artifact))
        request = Mock()
        with self.assertRaises(CharacterInitializationError):
            initialize(**self.context, llm_request=request, path=self.path)
        request.assert_not_called()


class CharacterInitializationIntegrationTests(unittest.TestCase):
    def test_production_transport_sends_exact_template_and_does_not_repair(self):
        import minimax
        from unittest.mock import patch

        messages = build_messages("Clouds drift.", "Clouds drift.", ["Clouds drift."])
        response = Mock(status_code=200, text="")
        response.json.return_value = {
            "choices": [{"message": {"content": '{"characters":[]}'}, "finish_reason": "stop"}]
        }
        with patch.object(minimax.requests, "post", return_value=response) as post, \
             patch.object(minimax, "append_prompt_history") as history, \
             patch.object(minimax, "normalize_llm_host_messages", side_effect=AssertionError("legacy prompt mutation")):
            with tempfile.TemporaryDirectory() as directory:
                result, _, _ = initialize(
                    "Clouds drift.", "Clouds drift.", ["Clouds drift."],
                    llm_request=minimax.ask_llm, path=Path(directory) / "canon.json",
                )
            self.assertEqual(result["characters"], [])
            self.assertEqual(post.call_args.kwargs["json"]["messages"], messages)
            self.assertNotIn("response_format", post.call_args.kwargs["json"])
            post.assert_called_once()
            self.assertEqual(history.call_args_list[0].args[0], messages)
            self.assertEqual(history.call_args_list[1].kwargs["metadata"]["entry_type"], "response")

    def test_truncated_response_is_rejected_even_if_json_is_valid(self):
        import minimax
        from unittest.mock import patch
        response = Mock(status_code=200, text="")
        response.json.return_value = {
            "choices": [{"message": {"content": '{"characters":[]}'}, "finish_reason": "length"}]
        }
        with patch.object(minimax.requests, "post", return_value=response) as post, \
             patch.object(minimax, "append_prompt_history"):
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "canon.json"
                with self.assertRaisesRegex(CharacterInitializationError, "truncated"):
                    initialize("Clouds drift.", "Clouds drift.", ["Clouds drift."],
                               llm_request=minimax.ask_llm, path=path)
                self.assertFalse(path.exists())
            post.assert_called_once()

    def test_p4_failure_does_not_trigger_runtime_supervisor(self):
        import minimax
        from unittest.mock import patch
        with patch.object(minimax, "reset_console_logs"), \
             patch.object(minimax, "clear_state_media_output"), \
             patch.object(minimax, "_run_main", side_effect=CharacterInitializationError("bad P4 result")) as run:
            with self.assertRaisesRegex(CharacterInitializationError, "bad P4 result"):
                minimax.main()
            run.assert_called_once()


if __name__ == "__main__":
    unittest.main()
