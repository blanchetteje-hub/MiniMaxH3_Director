import unittest
import tempfile
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from pipeline import load_story, load_subjects, parse_args, resolve_run


class InlineStoryTests(unittest.TestCase):
    def setUp(self):
        self.engine = Mock()
        self.engine.DEFAULT_GENERATED_PROMPT_MEGAPIXELS = 0.2
        self.engine.DEFAULT_GENERATED_PROMPT_STEPS = 4
        self.engine.DEFAULT_VISUAL_STYLE = "cinematic"
        self.engine.LORA_DIRECTORY = "loras"
        self.engine.STORY_FILE = "story.txt"
        self.engine.parse_story_beat_instructions.side_effect = lambda raw: (raw, "")

    def test_steps_default_and_override(self):
        self.assertEqual(parse_args(self.engine, ["8", "6"]).steps, 4)
        self.assertEqual(parse_args(self.engine, ["8", "6", "--steps", "6"]).steps, 6)

    def test_inline_story_overrides_file(self):
        args = parse_args(self.engine, ["8", "6", "--new", "--story", "A traveler arrives."])
        self.assertEqual(load_story(args, self.engine), ("A traveler arrives.", ""))
        self.engine.load_text_file.assert_not_called()

    def test_file_fallback(self):
        self.engine.load_text_file.return_value = "File story."
        self.assertEqual(load_story(SimpleNamespace(story=None), self.engine), ("File story.", ""))
        self.engine.load_text_file.assert_called_once_with("story.txt")

    def test_blank_inline_story_rejected(self):
        with self.assertRaises(SystemExit):
            parse_args(self.engine, ["8", "6", "--story", "  "])


    def test_inline_subjects_preserve_numbering_and_explicit_picture_binding(self):
        args = parse_args(self.engine, ["8", "6", "--subject3", "Lantern, made of brass.",
                                        "--subject1", "Elias, referenced in <Picture 2>."])
        self.assertEqual(load_subjects(args, self.engine),
                         "<Subject 1> is Elias, referenced in <Picture 2>.\n"
                         "<Subject 3> is Lantern, made of brass.")
        self.engine.load_text_file.assert_not_called()

    def test_resume_uses_saved_subjects(self):
        args = parse_args(self.engine, ["--run", "data/runs/example"])
        self.assertEqual(load_subjects(args, self.engine, {"subjects": "Saved definitions"}),
                         "Saved definitions")
        self.engine.load_text_file.assert_not_called()

    def test_subject_file_fallback(self):
        self.engine.SUBJECT_DEFINITIONS_FILE = "subjects.txt"
        self.engine.load_text_file.return_value = "File definitions"
        args = parse_args(self.engine, ["8", "6"])
        self.assertEqual(load_subjects(args, self.engine), "File definitions")
        self.engine.load_text_file.assert_called_once_with("subjects.txt", required=False)

    def test_blank_subject_rejected(self):
        with self.assertRaises(SystemExit):
            parse_args(self.engine, ["8", "6", "--subject6", " "])


    def test_resume_reads_manifest_without_resolving_external_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            identity = dict(version=1, story="Saved story", subjects="Saved subjects",
                            duration=8.0, count=6, megapixels=0.4, steps=9, seed=42,
                            canon="Saved canon", exclusions=["excluded"], loras=[],
                            authored={}, instructions="", style="Saved style",
                            no_music=True, bypass=True, existing_beats=["Saved beat"])
            manifest = root / "inputs.json"
            manifest.write_text(json.dumps(identity), encoding="utf-8")
            original = manifest.read_bytes()
            args = parse_args(self.engine, ["--run", directory])
            self.engine.reset_mock()
            self.assertEqual(resolve_run(args, self.engine), (root.resolve(), identity))
            self.assertEqual(self.engine.mock_calls, [])
            self.assertEqual(manifest.read_bytes(), original)

    def test_resume_rejects_authoring_overrides(self):
        for override in (["--story", "Different story"], ["--seed", "1"],
                         ["--subject2", "Different subject"], ["8", "6"],
                         ["--image1", "different.png"], ["--existing"]):
            with self.subTest(override=override), self.assertRaises(SystemExit):
                parse_args(self.engine, ["--run", "example", *override])

    def test_resume_can_stop_after_director(self):
        args = parse_args(self.engine, ["--run", "example", "--test-prompt-generation"])
        self.assertTrue(args.prompts_only)
        self.assertFalse(args.beats_only)
