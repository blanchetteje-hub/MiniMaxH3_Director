"""P5 contract, canonical map and reference description without a live model."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

import environment_initialization as env

STORY = "Amy runs a medieval tavern where she serves drinks to magical creatures. She closes it for the night."
SUBJECTS = "<Subject 1> is Amy, a 25-year-old female barkeep."
EXPANDED = "Amy lines clay mugs beneath copper taps. A faun enters; dryads, a pixie, a troll and a unicorn visit. Amy bolts the heavy oak door."
BEATS = ["Amy lines up mugs behind the bar.", "A faun enters; Amy pours a drink.",
         "Two dryads glide to the bar; a pixie flutters above them.",
         "A troll pays; a unicorn nudges a stool.", "Amy calls last call.", "Amy closes the door."]


def fixture():
    def item(name, kind, dimensions, pos, appearance, role, **extra):
        return {"name": name, "description": f"{appearance}; {dimensions}; {pos}",
                "kind": role, **extra}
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
    def test_prompt_freezes_opening_environment(self):
        system, user = env.build_messages(STORY, EXPANDED, BEATS, SUBJECTS)
        self.assertIn("immediately before Beat 1 begins", system["content"])
        self.assertIn("Use the beats as a guide to staging and accessibility.", system["content"])
        self.assertIn("Describe one opening snapshot, not a sequence of events.", system["content"])
        self.assertIn("Include story-relevant objects already on the set.", system["content"])
        for beat in BEATS:
            self.assertIn(beat, user["content"])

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
        for change in ("duplicate", "missing_description", "empty_description", "unsupported_kind", "bad_capability", "extra_field"):
            value = fixture()
            items = value["items"]
            if change == "duplicate":
                items.append(copy.deepcopy(items[0]))
            elif change == "missing_description":
                del items[0]["description"]
            elif change == "empty_description":
                items[0]["description"] = ""
            elif change == "extra_field":
                items[0]["position"] = "west wall"
            elif change == "unsupported_kind":
                items[0]["kind"] = "chair"
            else:
                items[0]["capabilities"]["openable"] = "yes"
            with self.subTest(change=change), self.assertRaises(ValueError):
                env.parse_result(value)
        with self.assertRaisesRegex(ValueError, "Duplicate JSON key"):
            env.parse_result('{"overall_location":"a","overall_location":"b","items":[]}')

    def test_natural_language_scale_and_position_need_no_measurements(self):
        raw = {"overall_location": "cottage", "name": "Kitchen",
               "appearance": "Stone walls and morning sunlight", "dimensions": "Small rectangular room",
               "circulation": "Clear path from the door to the table",
               "items": [{"name": "Table", "description": "Waist-high oak table beside the window, accessible from both ends",
                          "kind": "movable_support"}]}
        result = env.parse_result(raw)
        self.assertIn(raw["items"][0]["description"], result["setting_description"])
        self.assertEqual(result["location_state"]["objects"][0]["description"],
                         raw["items"][0]["description"])
        self.assertEqual(env.parse_result({k: result[k] for k in ("overall_location", "location_state")}, saved=True), result)

    def test_open_space_without_furniture_is_valid(self):
        raw = {"overall_location": "desert", "name": "desert plain", "appearance": "Flat sand beneath sunlight",
               "dimensions": "100 m across the visible area", "circulation": "Unobstructed in every direction", "items": []}
        self.assertEqual(env.parse_result(raw)["starting_location"], "desert plain")

if __name__ == "__main__":
    unittest.main()
