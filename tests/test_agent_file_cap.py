"""Storlekstak på ws_current, /api/agent/file, _agent_edit_event och protocol-anrop (Issue #247)."""
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from studio.codex import protocol, workspace
from studio.web.routes_codex import CodexRoutes
from tests.test_non_string_json import call


class AgentFileSizeCapTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.realpath(self.tmp.name)
        self.big_path = os.path.join(self.root, "big.bin")
        with open(self.big_path, "wb") as f:
            f.write(b"A" * 5000)

    def test_ws_current_raises_when_file_exceeds_cap(self):
        with patch.object(workspace, "code_workspace_root", return_value=self.root), \
             patch.object(workspace, "CODE_MAX_EDIT_BYTES", 1000):
            with self.assertRaises(ValueError):
                workspace.ws_current("big.bin")
            self.assertEqual(workspace.ws_current("missing.txt"), "")

    def test_api_agent_file_returns_400_for_oversized_file(self):
        with patch("studio.web.server.code_enabled", return_value=True), \
             patch.object(workspace, "code_workspace_root", return_value=self.root), \
             patch.object(workspace, "CODE_MAX_EDIT_BYTES", 1000):
            resp = call("GET", "/api/agent/file?path=big.bin")
        self.assertTrue(resp.called)
        status = resp.call_args.args[1] if len(resp.call_args.args) > 1 else 200
        self.assertGreaterEqual(status, 400)
        self.assertLess(status, 500)
        self.assertNotIn("AAAA", str(resp.call_args.args[0]))

    def test_agent_edit_event_returns_error_without_large_diff(self):
        routes = object.__new__(CodexRoutes)
        ctx = MagicMock()
        ctx.needs_ok.return_value = True
        with patch.object(workspace, "code_workspace_root", return_value=self.root), \
             patch.object(workspace, "CODE_MAX_EDIT_BYTES", 1000):
            ev = routes._agent_edit_event({"path": "big.bin", "content": "x"}, ctx)
        self.assertIn("error", ev)
        self.assertNotIn("diff", ev)

    def test_protocol_write_and_edit_handle_oversized_file_cleanly(self):
        ctx = MagicMock()
        ctx.ask.return_value = True
        ctx.writes = []
        with patch.object(workspace, "code_workspace_root", return_value=self.root), \
             patch.object(workspace, "CODE_MAX_EDIT_BYTES", 1000):
            txt_w, _ = protocol.agent_tool_exec("write_file", {"path": "big.bin", "content": "x"}, ctx=ctx)
            self.assertIn("ERROR", txt_w)
            txt_e, _ = protocol.agent_tool_exec("edit_file", {"path": "big.bin", "old_text": "A", "new_text": "B"}, ctx=ctx)
            self.assertIn("ERROR", txt_e)
            txt_b, _ = protocol.agent_tool_exec("edit_file", {"path": "big.bin", "edits": [{"old_text": "A", "new_text": "B"}]}, ctx=ctx)
            self.assertIn("ERROR", txt_b)


if __name__ == "__main__":
    unittest.main()
