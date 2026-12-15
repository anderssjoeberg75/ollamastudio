"""JSON examples in assistant prose must not become executable tool calls."""
import unittest

from studio.codex.protocol import parse_tool_call


class ToolJSONFallbackTests(unittest.TestCase):
    def test_examples_and_name_only_objects_are_not_tool_calls(self):
        examples = [
            'Here is the README:\n```json\n{"tool":"write_file","path":"a","content":"b"}\n```\nDone.',
            '{"name":"todo","version":"1.0.0"}',
            'prefix {"tool":"tree"} suffix',
            '{"tool":"tree"} {"tool":"tree"}',
        ]
        for text in examples:
            with self.subTest(text=text):
                self.assertIsNone(parse_tool_call(text))

    def test_complete_tool_objects_and_explicit_tool_syntax_still_work(self):
        for text in ('{"tool":"tree"}', '```json\n{"tool":"tree"}\n```',
                     'TOOL tree'):
            with self.subTest(text=text):
                self.assertEqual(parse_tool_call(text), {"name": "tree", "args": {}})
