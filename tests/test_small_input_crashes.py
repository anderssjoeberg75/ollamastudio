"""Samlade småfel: oväntad indata får inte krascha (Issue #205)."""
import io
import json
import unittest
from unittest.mock import MagicMock, patch

import soup_train
from studio import runtime
from studio.harness.cvss_v31 import base_score
from studio.web.server import Handler


def _resp(raw):
    r = MagicMock()
    r.__enter__.return_value.read.return_value = raw
    return r


class RunningOnTests(unittest.TestCase):
    def test_non_dict_json_is_an_error_not_a_crash(self):
        with patch.object(runtime.urllib.request, "urlopen", return_value=_resp(b"[]")):
            models, err = runtime.running_on("http://x")
        self.assertEqual(models, [])
        self.assertTrue(err)

    def test_non_dict_model_entries_are_skipped(self):
        body = json.dumps({"models": ["llama3", {"name": "a"}]}).encode()
        with patch.object(runtime.urllib.request, "urlopen", return_value=_resp(body)):
            models, err = runtime.running_on("http://x")
        self.assertEqual(models, [{"name": "a"}])
        self.assertEqual(err, "")


def _post(path, raw):
    h = object.__new__(Handler)
    h.path = path
    h.headers = {"Content-Length": str(len(raw))}
    h.rfile = io.BytesIO(raw)
    h._host_ok = MagicMock(return_value=True)
    h._auth_ok = MagicMock(return_value=True)
    h._csrf_ok = MagicMock(return_value=True)
    h._send_json = MagicMock()
    h.do_POST()
    args = h._send_json.call_args.args
    return args[1] if len(args) > 1 else 200


class MalformedJsonTests(unittest.TestCase):
    def test_bad_payloads_answer_400_not_500(self):
        cases = (("/api/issue/fix", b'{"repo": "o/r", "issue_number": 1e999}'),
                 ("/api/chat", b'{"model": "m", "messages": "hello"}'),
                 ("/api/agent", b'{"model": "m", "messages": 5}'),
                 ("/api/gpu/unload", b'{"index": 1e999}'))
        with patch("studio.web.server.code_toggle_on", return_value=True):
            for path, raw in cases:
                with self.subTest(path=path):
                    self.assertEqual(_post(path, raw), 400)


class DatasetPreviewTests(unittest.TestCase):
    def test_malformed_rows_do_not_crash(self):
        rows = [{"messages": None}, {"messages": 5}, {"instruction": 5, "input": "x", "output": "y"},
                {"conversations": 3}]
        info = soup_train.inspect_jsonl("\n".join(json.dumps(r) for r in rows))
        self.assertIsInstance(info, dict)


class CvssDuplicateTests(unittest.TestCase):
    def test_duplicate_metric_is_rejected(self):
        self.assertIsNone(base_score("CVSS:3.1/AV:N/AV:P/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H"))
        self.assertIsNotNone(base_score("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H"))


class McpBackendTests(unittest.TestCase):
    def test_model_tools_use_the_configured_primary_backend(self):
        from studio.mcp import server as mcp
        with patch("studio.backends.PRIMARY", {"url": "http://gpu-box:11434", "label": "GPU0"}), \
             patch.object(mcp.urllib.request, "urlopen",
                          return_value=_resp(json.dumps({"models": [{"name": "a"}]}).encode())) as op:
            mcp.handle_tool_call("ollama_list_models", {})
        req = op.call_args.args[0]
        self.assertTrue(req.full_url.startswith("http://gpu-box:11434/"))


if __name__ == "__main__":
    unittest.main()
