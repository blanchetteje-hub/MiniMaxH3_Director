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


def canonical_fixture():
    def item(name, kind, bounds, appearance, role, mobility, access=None, **extra):
        return {"name": name, "type": kind, "bounds": bounds, "appearance": appearance,
                "world_state_role": role, "mobility": mobility, "solid": True,
                "access": access or {}, **extra}
    return {
        "overall_location": "Medieval fantasy tavern",
        "location_state": {
            "location": {"name": "Medieval fantasy tavern interior",
                         "appearance": "Timber-framed rectangular hall, sawdust floor, shuttered windows and candles",
                         "size": [10, 7, 3], "clearance": [1, 2.4]},
            "anchors": [
                item("Oak entrance door", "door", [0, 1, 0, 0, 1.6, 2.4], "Heavy oak, iron latch and bolt",
                     "fixture", "fixed", {"east": "Public aisle"}, capabilities={"openable": True, "lockable": True}),
                item("Bar", "counter", [2, 4.8, 0, 4, 0.8, 1.05], "Worn oak",
                     "fixture_support", "fixed", {"south": "Public aisle", "north": "Service aisle", "east": "East end opening"}, facing="south"),
                item("Copper taps", "tap fixture", [3, 5.2, 1.05, 0.6, 0.35, 0.35], "Polished copper",
                     "fixture", "fixed", {"north": "Service aisle"}, attached_to="Bar", facing="north"),
                item("Drip tray", "tray", [3, 4.95, 1.05, 0.6, 0.25, 0.03], "Copper",
                     "fixture_support", "fixed", attached_to="Bar"),
                item("Brass bell", "bell", [5.7, 5.2, 1.05, 0.2, 0.2, 0.2], "Tarnished brass",
                     "fixture", "fixed", {"north": "Service aisle"}, attached_to="Bar"),
                item("South shuttered window", "window", [2, 0, 1, 0.8, 0, 1.2], "Oak shutters",
                     "fixture", "fixed"),
                item("North candle sconce", "sconce", [2, 6.8, 1.6, 0.2, 0.2, 0.4], "Iron with tallow candle",
                     "fixture", "fixed"),
            ],
            "objects": [
                item("Stool", "stool", [7.4, 3.3, 0, 0.45, 0.45, 0.75], "Round oak seat",
                     "support", "movable"),
                item("Stool 2", "stool", [8.1, 3.3, 0, 0.45, 0.45, 0.75], "Round oak seat",
                     "support", "movable"),
                item("Round table 1", "table", [8, 4.7, 0, 1, 1, 0.75], "Dark oak",
                     "support", "movable"),
                item("Round table 2", "table", [8, 1, 0, 1, 1, 0.75], "Dark oak",
                     "support", "movable"),
                item("Bench", "bench", [3, 0.1, 0, 1.8, 0.4, 0.45], "Rough oak",
                     "support", "movable"),
            ],
            "walkways": [
                {"name": "Public aisle", "bounds": [0, 1, 0, 7.2, 3.8, 2.4]},
                {"name": "East end opening", "bounds": [6, 4.8, 0, 1.2, 1.8, 2.4]},
                {"name": "Service aisle", "bounds": [2, 5.6, 0, 4, 1.2, 2.4]},
            ],
        },
    }


def fixture():
    raw = canonical_fixture()
    loc = raw["location_state"]["location"]
    items = []
    for item in raw["location_state"]["anchors"]+raw["location_state"]["objects"]:
        kind = {"fixture":"fixture", "fixture_support":"fixed_support", "support":"movable_support"}[item["world_state_role"]]
        if item["type"] == "door":
            kind = "opening"
        row = {key:item[key] for key in ("name","type","bounds","appearance")}
        row.update(kind=kind, access=list(item["access"]))
        row.update({key:item[key] for key in ("capabilities","attached_to","facing") if key in item})
        items.append(row)
    return {"overall_location":raw["overall_location"], **loc, "items":items}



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
        self.assertIn("Clear floor zone", reference)
        self.assertIn("1 m wide", reference)
        self.assertIn("north side of Bar", reference)
        self.assertIn("west boundary", reference)
        self.assertIn("north area", positions["bar"])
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
        for change in ("duplicate", "missing_bounds", "movable_anchor", "unsupported_role", "bad_capability"):
            value = canonical_fixture()
            state = value["location_state"]
            if change == "duplicate":
                state["objects"].append(copy.deepcopy(state["anchors"][0]))
            elif change == "missing_bounds":
                del state["objects"][0]["bounds"]
            elif change == "movable_anchor":
                state["anchors"][0]["mobility"] = "movable"
            elif change == "unsupported_role":
                state["objects"][0]["world_state_role"] = "chair"
            else:
                state["anchors"][0]["capabilities"]["openable"] = "yes"
            with self.subTest(change=change), self.assertRaises(ValueError):
                env._parse_canonical(value)
        with self.assertRaisesRegex(ValueError, "Duplicate JSON key"):
            env.parse_result('{"overall_location":"a","overall_location":"b","location_state":{}}')

    def test_geometry_rejects_conflicts(self):
        for change, error in [
            ("outside", "outside location"), ("overlap", "Overlapping solid"),
            ("blocked", "intersects solid"), ("access", "does not touch"),
            ("no_door_access", "opening needs a walkway"), ("disconnected", "Disconnected"),
            ("attachment", "does not touch its attachment"), ("duplicate_bounds", "Overlapping solid"),
            ("nan", "finite nonnegative"),
        ]:
            value = canonical_fixture()
            state = value["location_state"]
            if change == "outside":
                state["objects"][0]["bounds"][0] = 11
            elif change == "overlap":
                state["objects"][1]["bounds"][0] = 7.5
            elif change == "blocked":
                state["objects"][0]["bounds"][0] = 5
            elif change == "access":
                state["anchors"][1]["access"]["north"] = "Public aisle"
            elif change == "no_door_access":
                state["anchors"][0]["access"] = {}
            elif change == "disconnected":
                state["walkways"].append({"name": "Remote pocket", "bounds": [9, 6, 0, 1, 1, 2.4]})
            elif change == "attachment":
                state["anchors"][2]["bounds"][0] = 8
            elif change == "duplicate_bounds":
                state["objects"][1]["bounds"] = state["objects"][0]["bounds"].copy()
            else:
                state["location"]["size"][0] = float("nan")
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, error):
                env._parse_canonical(value)

    def test_h3_and_director_get_same_quantitative_layout(self):
        result = env.parse_result(fixture())
        state = result["location_state"]
        ref = result["setting_description"]
        self.assertIn("4 m east-west × 0.8 m north-south × 1.05 m high", ref)
        self.assertIn("attached to Bar", ref)
        self.assertIn("south side of Bar", ref)
        self.assertIn("north side of Bar", ref)
        self.assertIn("north side of Copper taps", ref)
        self.assertIn("connects to Clear floor zone", ref)
        self.assertNotIn("e-16", ref)
        self.assertEqual(state["location"]["size"], [10, 7, 3])
        self.assertEqual(state["anchors"][1]["bounds"], [2, 4.8, 0, 4, 0.8, 1.05])

    def test_generated_routes_reject_blocked_or_disconnected_access(self):
        raw = fixture()
        bar = raw["items"][1]
        bar["bounds"][1] = 6.2
        # Move attached items with their parent so the north side is now blocked by the room edge.
        for item in raw["items"]:
            if item.get("attached_to") == "Bar":
                item["bounds"][1] += 1.4
        # Remove the sconce to avoid another collision masking the missing service aisle.
        raw["items"] = [x for x in raw["items"] if x["name"] != "North candle sconce"]
        with self.assertRaisesRegex(ValueError, "no clear north approach"):
            env.parse_result(raw)

        raw = {"overall_location":"room","name":"Room","appearance":"Stone", "size":[8,6,3],
               "clearance":[1,2], "items":[
                   {"name":"wall","type":"wall","appearance":"Stone","kind":"fixture","bounds":[4,0,0,0,6,3]},
                   {"name":"west door","type":"door","appearance":"Oak","kind":"opening","bounds":[0,2,0,0,1.5,2.2],"access":["east"]},
                   {"name":"east door","type":"door","appearance":"Oak","kind":"opening","bounds":[8,2,0,0,1.5,2.2],"access":["west"]}]}
        with self.assertRaisesRegex(ValueError, "not connected"):
            env.parse_result(raw)

    def test_open_space_without_furniture_is_valid(self):
        raw = {"overall_location": "desert", "name": "desert plain", "appearance": "Flat sand beneath sunlight",
               "size": [100, 100, 10], "clearance": [1, 2], "items": []}
        self.assertEqual(env.parse_result(raw)["starting_location"], "desert plain")

    def test_p5_failure_does_not_restart_pipeline(self):
        with patch.object(minimax, "reset_console_logs"), patch.object(minimax, "clear_state_media_output"), \
             patch.object(minimax, "_run_main", side_effect=env.EnvironmentInitializationError("bad map")) as run:
            with self.assertRaises(env.EnvironmentInitializationError):
                minimax.main()
            run.assert_called_once()


if __name__ == "__main__":
    unittest.main()
