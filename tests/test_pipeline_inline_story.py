import unittest
from types import SimpleNamespace
from unittest.mock import Mock
from pipeline import load_story, parse_args


class InlineStoryTests(unittest.TestCase):
    def setUp(self):
        self.engine = Mock()
        self.engine.DEFAULT_GENERATED_PROMPT_MEGAPIXELS = 0.2
        self.engine.DEFAULT_VISUAL_STYLE = "cinematic"
        self.engine.LORA_DIRECTORY = "loras"
        self.engine.STORY_FILE = "story.txt"
        self.engine.parse_story_beat_instructions.side_effect = lambda raw: (raw, "")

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
