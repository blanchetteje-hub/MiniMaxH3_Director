"""P5 visual map and 360-reference integration without a live model."""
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
    def item(name, kind, dimensions, pos, appearance, role, **extra):
        return {"name": name, "type": kind, "dimensions": dimensions, "position": pos,
                "appearance": appearance}
    return {
        "overall_location": "Medieval fantasy tavern",
        "name": "Medieval fantasy tavern interior",
        "appearance": "Timber-framed rectangular hall, sawdust floor, shuttered windows and candles",
        "dimensions": "10 m east-west, 7 m north-south, 3 m high",
        "circulation": ("Clear 1.6 m public aisle from the west entrance to the south side of Bar. "
                        "A 1.2 m opening around its east end connects to the 1.2 m service aisle "
                        "behind the Bar on its north side; keep routes between the tables clear."),
        "items": [
            item("Oak entrance door", "door", "1.6 m wide, 2.4 m high",
                 "west wall 1 m north of southwest corner", "Heavy oak, iron latch and bolt",
                 "fixture", capabilities={"openable": True, "lockable": True}),
            item("Bar", "counter", "4 m long, 0.8 m deep, 1.05 m high",
                 "north side 1.2 m from north wall; runs east-west; faces south",
                 "Worn oak", "fixed_support"),
            item("Copper taps", "tap fixture", "0.6 m wide, 0.35 m high",
                 "mounted on Bar top halfway along its length; handles accessible from north side",
                 "Polished copper", "fixture"),
            item("Drip tray", "tray", "0.6 m wide, 0.25 m deep",
                 "on Bar top directly beneath Copper taps", "Copper", "movable_support"),
            item("Brass bell", "bell", "0.2 m wide, 0.2 m high",
                 "on Bar top 0.2 m from east end", "Tarnished brass", "movable_support"),
            item("South shuttered window", "window", "0.8 m wide, 1.2 m high",
                 "south wall 2 m east of southwest corner; sill 1 m high", "Oak shutters", "fixture"),
            item("North candle sconce", "sconce", "0.2 m wide, 0.4 m high",
                 "north wall 2 m east of northwest corner; base 1.6 m high", "Iron with tallow candle", "fixture"),
            item("Stool", "stool", "0.45 m diameter, 0.75 m high",
                 "east side 2.2 m from east wall", "Round oak seat", "movable_support"),
            item("Round table 1", "table", "1 m diameter, 0.75 m high",
                 "northeast corner 1 m from east wall and 1.3 m from north wall", "Dark oak", "movable_support"),
            item("Round table 2", "table", "1 m diameter, 0.75 m high",
                 "southeast corner 1 m from east and south walls", "Dark oak", "movable_support"),
        ],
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
        self.assertIn("1.2 m service aisle", reference)
        self.assertIn("10 m east-west", reference)
        self.assertIn("north side", reference)
        self.assertIn("west wall", reference)
        self.assertIn("1.2 m from north wall", positions["bar"])
        self.assertNotIn("Amy", reference)
        first, location_id = seed_canonical_static_location_state(empty_world_state(), result["location_state"])
        second, second_id = seed_canonical_static_location_state(empty_world_state(), result["location_state"])
        self.assertEqual(first, second)
        self.assertEqual(location_id, second_id)
        self.assertEqual(first["props"], {})
        self.assertEqual(len(result["location_state"]["objects"]), len(fixture()["items"]))
        self.assertEqual(result["location_state"]["anchors"], [])

    def test_prompt_freezes_opening_environment(self):
        system, user = env.build_messages(STORY, EXPANDED, BEATS, SUBJECTS)
        self.assertIn("immediately before Beat 1 begins", system["content"])
        self.assertIn("Use beats only to identify characters", system["content"])
        self.assertIn("Never use later events to add, move, damage or change objects", system["content"])
        self.assertIn(BEATS[3], user["content"])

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
        for change in ("duplicate", "missing_dimensions", "vague_dimensions", "extra_field", "missing_position"):
            value = fixture()
            items = value["items"]
            if change == "duplicate":
                items.append(copy.deepcopy(items[0]))
            elif change == "missing_dimensions":
                del items[0]["dimensions"]
            elif change == "vague_dimensions":
                items[0]["dimensions"] = "fairly large"
            elif change == "missing_position":
                del items[0]["position"]
            elif change == "extra_field":
                items[0]["unexpected"] = "yes"
            with self.subTest(change=change), self.assertRaises(ValueError):
                env.parse_result(value)
        with self.assertRaisesRegex(ValueError, "Duplicate JSON key"):
            env.parse_result('{"overall_location":"a","overall_location":"b","items":[]}')

    def test_h3_and_director_receive_same_relative_layout(self):
        result = env.parse_result(fixture())
        state = result["location_state"]
        ref = result["setting_description"]
        self.assertIn("4 m long, 0.8 m deep, 1.05 m high", ref)
        self.assertIn("mounted on Bar top halfway along its length", ref)
        self.assertIn("directly beneath Copper taps", ref)
        self.assertIn("1.2 m opening around its east end", ref)
        self.assertIn("1.2 m service aisle", ref)
        self.assertEqual(state["location"]["dimensions"], "10 m east-west, 7 m north-south, 3 m high")
        self.assertNotIn("bounds", json.dumps(state))
        self.assertNotIn("walkways", state)
        self.assertEqual(state["objects"][1]["position"], fixture()["items"][1]["position"])
        self.assertEqual(env.parse_result({k: result[k] for k in ("overall_location", "location_state")}, saved=True), result)

    def test_obsolete_simulator_metadata_is_ignored(self):
        raw = fixture()
        expected = env.parse_result(raw)
        raw["items"][0]["kind"] = "container"
        raw["items"][0]["capabilities"] = {"not_a_real_capability": "anything"}
        self.assertEqual(env.parse_result(raw), expected)
        self.assertNotIn("world_state_role", json.dumps(expected))
        self.assertNotIn("capabilities", json.dumps(expected))

    def test_open_space_without_furniture_is_valid(self):
        raw = {"overall_location": "desert", "name": "desert plain", "appearance": "Flat sand beneath sunlight",
               "dimensions": "100 m across the visible area", "circulation": "Unobstructed in every direction", "items": []}
        self.assertEqual(env.parse_result(raw)["starting_location"], "desert plain")

    def test_p5_failure_does_not_restart_pipeline(self):
        with patch.object(minimax, "reset_console_logs"), patch.object(minimax, "clear_state_media_output"), \
             patch.object(minimax, "_run_main", side_effect=env.EnvironmentInitializationError("bad map")) as run:
            with self.assertRaises(env.EnvironmentInitializationError):
                minimax.main()
            run.assert_called_once()


if __name__ == "__main__":
    unittest.main()
