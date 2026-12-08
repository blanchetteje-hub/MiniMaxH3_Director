import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import minimax


class SummaryToStoryPipelineTests(unittest.TestCase):
    def test_story_pipeline_uses_standard_profiles_and_large_request_budgets(self):
        self.assertIs(
            minimax.LLM_PURPOSE_PROFILES["story_expansion"],
            minimax.SMART_CREATIVE_LLM_SETTINGS,
        )
        self.assertIs(
            minimax.LLM_PURPOSE_PROFILES["story_to_beats"],
            minimax.SMART_EXTRACTOR_LLM_SETTINGS,
        )
        self.assertEqual(
            minimax.LLM_PURPOSE_CONTEXT_TOKEN_BUDGETS["story_expansion"],
            minimax.STORY_PIPELINE_CONTEXT_TOKEN_BUDGET,
        )
        self.assertEqual(
            minimax.LLM_PURPOSE_MAX_OUTPUT_TOKENS["story_expansion"],
            12000,
        )

    def test_story_expansion_prompt_uses_target_runtime_and_source_summary(self):
        messages = minimax.build_story_expansion_messages(
            "A ranger crosses a flooded valley.",
            64,
            total_segments=8,
        )
        system, user = [message["content"] for message in messages]
        self.assertIn("film-ready story", system)
        self.assertIn("physically unambiguous prose", system)
        self.assertIn('"story"', system)
        self.assertIn("author's final event", system)
        self.assertIn("A ranger crosses a flooded valley.", user)
        self.assertIn("TOTAL FILM DURATION: 64 seconds", user)
        self.assertIn("REQUESTED CLIPS: 8", user)

    def test_story_location_extractor_uses_expanded_story_only(self):
        expanded = (
            "Mara begins in the bell tower above the old harbor. "
            "She later crosses the city and reaches the northern gate."
        )
        messages = minimax.build_story_location_messages(expanded)
        prompt = messages[0]["content"] + "\n" + messages[1]["content"]
        self.assertIn("complete expanded story", prompt)
        self.assertIn("overall_location", prompt)
        self.assertIn("starting_location", prompt)
        self.assertIn("The scene starts in", prompt)
        self.assertIn(expanded, prompt)

        calls = []

        def llm_request(messages, **kwargs):
            calls.append((messages, kwargs))
            return {
                "overall_location": "the old harbor city",
                "starting_location": "the bell tower above the old harbor",
            }

        result = minimax.extract_story_locations(
            expanded,
            llm_request=llm_request,
            history_metadata={"run_id": "test"},
        )
        self.assertEqual(
            result,
            {
                "overall_location": "the old harbor city",
                "starting_location": "the bell tower above the old harbor",
            },
        )
        self.assertEqual(
            calls[0][1]["history_metadata"]["purpose"],
            "story_location_extract",
        )
        self.assertNotIn("context_token_budget", calls[0][1])
        self.assertEqual(
            minimax.LLM_DEFAULT_CONTEXT_TOKEN_BUDGET,
            minimax.LLM_CONTEXT_TOKEN_BUDGET,
        )

    def test_story_location_parser_strips_sentence_wrapper(self):
        self.assertEqual(
            minimax.parse_story_location_result({
                "overall_location": "the village",
                "starting_location": "The scene starts in the tavern.",
            }),
            {
                "overall_location": "the village",
                "starting_location": "the tavern",
            },
        )
        self.assertEqual(
            minimax.normalize_story_starting_location(
                "Scene begins in the upper market."
            ),
            "the upper market",
        )

    def test_story_location_parser_rejects_missing_location(self):
        with self.assertRaises(ValueError):
            minimax.parse_story_location_result({
                "overall_location": "the harbor city",
                "starting_location": "",
            })

    def test_story_to_beats_prompt_defers_subject_identity_to_raw(self):
        messages = minimax.build_story_to_beats_messages(
            "Mara must leave the tower and cross the bridge.",
            "Mara leaves the tower. Mara crosses the bridge.",
            8,
        )
        system, user = [message["content"] for message in messages]
        self.assertIn("complete chronological film plan", system)
        self.assertIn("each individual action and terminal result", system)
        self.assertIn("unnamed participants by their natural story roles", system)
        self.assertIn('"beat_number"', system)
        self.assertIn("REQUIRED CLIPS: 8", user)
        self.assertIn("Mara must leave the tower and cross the bridge.", user)
        self.assertIn("Mara leaves the tower. Mara crosses the bridge.", user)

    def test_timestamp_cleanup_removes_story_clock_times_only(self):
        cases = {
            "At 12:00:32 the front door slams open.": "The front door slams open.",
            "By 12:00:55 the last attackers fall.": "The last attackers fall.",
            "Mara fires at 00:01.500, then runs to the gate.": (
                "Mara fires then runs to the gate."
            ),
            "Mara waits for 5 seconds, then runs.": (
                "Mara waits for 5 seconds, then runs."
            ),
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assertEqual(
                    minimax.strip_story_beat_timestamps(source),
                    expected,
                )

    def test_story_derived_macro_arc_is_one_event_per_beat(self):
        beats = [
            "Mara opens the gate.",
            "Mara walks through the gate.",
            "Mara closes the gate.",
        ]
        arc = minimax._story_derived_macro_arc(beats)
        phase = arc["phases"][0]
        self.assertEqual((phase["beat_start"], phase["beat_end"]), (1, 3))
        self.assertEqual(
            [event["event"] for event in phase["required_events"]],
            beats,
        )
        self.assertEqual(
            [event["beat_number"] for event in phase["required_events"]],
            [1, 2, 3],
        )
        self.assertEqual(phase["required_events"][1]["depends_on"], ["E1"])
        self.assertTrue(all(
            event["state_effects"] == []
            for event in phase["required_events"]
        ))
        self.assertEqual(phase["characters_introduced"], [])

    def test_two_pass_generation_saves_beats_without_semantic_audit(self):
        expanded_story = "Mara opens the gate, crosses the bridge, and closes it."
        texts = ["Mara opens the gate.", "Mara crosses the bridge.", "Mara closes the gate."]
        raw_beats = {"beats": [{"beat_number": i, "beat_text": t} for i, t in enumerate(texts, 1)]}
        calls = []
        def llm_request(messages, **kwargs):
            purpose = kwargs["history_metadata"]["purpose"]
            calls.append(purpose)
            return {"story": expanded_story} if purpose == "story_expansion" else raw_beats
        with tempfile.TemporaryDirectory() as directory, patch.object(
            minimax, "_run_forward_beat_validation", side_effect=AssertionError("legacy audit")
        ):
            result = minimax.generate_beats_via_story_expansion(
                expanded_story, 3, path=str(Path(directory) / "beats.txt"),
                story_arc_path=str(Path(directory) / "story_arc.json"),
                expanded_story_path=str(Path(directory) / "expanded_story.txt"),
                llm_request=llm_request, duration_seconds=24,
            )
            self.assertEqual(result, texts)
            self.assertEqual((Path(directory) / "expanded_story.txt").read_text().strip(), expanded_story)
        self.assertEqual(calls, ["story_expansion", "story_to_beats"])


if __name__ == "__main__":
    unittest.main()
