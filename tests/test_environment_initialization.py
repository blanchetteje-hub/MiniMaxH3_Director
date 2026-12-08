"""P5 contract, WorldState and 360-reference integration without a live model."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import environment_initialization as env
import minimax
from world_state import empty_world_state, seed_canonical_static_location_state

STORY = "Amy runs a medieval tavern where she serves drinks to magical creatures. She closes it for the night."
SUBJECTS = "<Subject 1> is Amy, a 25-year-old female barkeep."
EXPANDED = "Amy lines clay mugs beneath copper taps. A faun enters; dryads, a pixie, a troll and a unicorn visit. Amy bolts the heavy oak door."
BEATS = ["Amy lines up mugs behind the bar.", "A faun enters; Amy pours a drink.",
         "Two dryads glide to the bar; a pixie flutters above them.",
         "A troll pays; a unicorn nudges a stool.", "Amy calls last call.", "Amy closes the door."]


def fixture():
    return {
        "overall_location": "Medieval fantasy tavern",
        "location_state": {
            "location": {"name": "Medieval fantasy tavern interior", "appearance": "Timber-framed hall, sawdust floor, shuttered windows and candles",
                         "dimensions": "10 m east-west by 7 m north-south, 3 m high",
                         "circulation": "1.2 m aisle along the bar; 1 m opening at its east end to reach the service side. Keep west entrance clear."},
            "anchors": [
                {"name": "Oak entrance door", "type": "door", "position": "west wall center",
                 "dimensions": "1 m wide by 2 m high", "appearance": "Heavy oak, iron latch and bolt",
                 "world_state_role": "fixture", "mobility": "fixed", "capabilities": {"openable": True, "lockable": True}},
                {"name": "Bar", "type": "counter", "position": "north side, 1.2 m from north wall, east end open",
                 "dimensions": "4 m long by 0.7 m deep by 1 m high", "appearance": "Oak counter with copper taps",
                 "world_state_role": "fixture_support", "mobility": "fixed"},
            ],
            "objects": [
                {"name": "Stool", "type": "stool", "position": "south of bar, outside aisle",
                 "dimensions": "0.4 m diameter by 0.7 m high", "appearance": "Oak",
                 "world_state_role": "support", "mobility": "movable"},
            ],
        },
    }


class EnvironmentInitializationTests(unittest.TestCase):
    def test_one_request_and_map_used_by_both_consumers(self):
        model = Mock(return_value=json.dumps(fixture()))
        result = minimax.extract_consolidated_environment(
            EXPANDED, story=STORY, beats=BEATS, subject_definitions=SUBJECTS,
            llm_request=model)
        model.assert_called_once()
        messages = model.call_args.args[0]
        self.assertEqual(messages, env.build_messages(STORY, EXPANDED, BEATS, SUBJECTS,
                                                       visual_style=minimax.DEFAULT_VISUAL_STYLE))
        self.assertEqual(model.call_args.kwargs["history_metadata"]["purpose"], env.PURPOSE)
        self.assertEqual(model.call_args.kwargs["max_retries"], 1)
        self.assertTrue(model.call_args.kwargs["complete_prompt"])
        self.assertIsNone(model.call_args.kwargs["response_format"])
        self.assertEqual(result["starting_location"], result["location_state"]["location"]["name"])
        reference = minimax.build_location_reference_h3_prompt(result["setting_description"])
        positions = minimax._director_static_position_map(result["location_state"])
        self.assertIn("360 orbital", reference)
        self.assertIn("1 m opening at its east end", reference)
        self.assertIn("west wall center", reference)
        self.assertIn("north side", positions["bar"])
        self.assertNotIn("Amy", reference)
        first, location_id = seed_canonical_static_location_state(empty_world_state(), result["location_state"])
        second, second_id = seed_canonical_static_location_state(empty_world_state(), result["location_state"])
        self.assertEqual(first, second)
        self.assertEqual(location_id, second_id)
        props = {p["name"]: p for p in first["props"].values()}
        self.assertEqual(props["Bar"]["mobility"], "fixed")
        self.assertEqual(props["Stool"]["mobility"], "movable")
        self.assertTrue(props["Oak entrance door"]["capabilities"]["openable"])

    def test_checkpoint_reuse_and_invalidation(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "environment_canon.json"
            model = Mock(return_value=fixture())
            kwargs = dict(visual_style="cinematic", llm_request=model, path=path)
            first = env.initialize(STORY, EXPANDED, BEATS, SUBJECTS, **kwargs)
            model.assert_called_once()
            self.assertEqual(env.initialize(STORY, EXPANDED, BEATS, SUBJECTS, **kwargs), first)
            model.assert_called_once()
            env.initialize(STORY, EXPANDED, BEATS + ["The lights go out."], SUBJECTS, **kwargs)
            self.assertEqual(model.call_count, 2)
            original = path.read_bytes()
            model.side_effect = None
            model.return_value = '{"invalid":'
            with self.assertRaises(env.EnvironmentInitializationError):
                env.initialize(STORY, EXPANDED, BEATS, SUBJECTS, **kwargs, reuse_saved=False)
            self.assertEqual(model.call_count, 3)
            self.assertEqual(path.read_bytes(), original)

    def test_invalid_map_and_duplicate_keys_rejected(self):
        for change in ("duplicate", "missing_position", "movable_anchor", "unsupported_role", "bad_capability"):
            value = fixture()
            state = value["location_state"]
            if change == "duplicate":
                state["objects"].append(copy.deepcopy(state["anchors"][0]))
            elif change == "missing_position":
                del state["objects"][0]["position"]
            elif change == "movable_anchor":
                state["anchors"][0]["mobility"] = "movable"
            elif change == "unsupported_role":
                state["objects"][0]["world_state_role"] = "chair"
            else:
                state["anchors"][0]["capabilities"]["openable"] = "yes"
            with self.subTest(change=change), self.assertRaises(ValueError):
                env.parse_result(value)
        with self.assertRaisesRegex(ValueError, "Duplicate JSON key"):
            env.parse_result('{"overall_location":"a","overall_location":"b","location_state":{}}')

    def test_open_space_without_furniture_is_valid(self):
        raw = {"overall_location": "desert", "location_state": {
            "location": {"name": "desert plain", "appearance": "Flat sand beneath sunlight",
                         "dimensions": "100 m of open terrain", "circulation": "Unobstructed in every direction"},
            "anchors": [], "objects": []}}
        self.assertEqual(env.parse_result(raw)["starting_location"], "desert plain")

    def test_p5_failure_does_not_restart_pipeline(self):
        with patch.object(minimax, "reset_console_logs"), patch.object(minimax, "clear_state_media_output"), \
             patch.object(minimax, "_run_main", side_effect=env.EnvironmentInitializationError("bad map")) as run:
            with self.assertRaises(env.EnvironmentInitializationError):
                minimax.main()
            run.assert_called_once()


if __name__ == "__main__":
    unittest.main()
