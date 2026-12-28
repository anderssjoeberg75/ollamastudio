"""Tester för Agentor-arkitektur i Ollama Studio:
- Docker-sandbox för Codex-kommandokörning
- Tolerant verktygstolkning och tankefiltrering
- Inbyggd MCP-server för extern styrning
"""
import json
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from studio import config
from studio.codex.protocol import (
    parse_tool_call,
    recover_garbled_tool_args,
    strip_think_tags,
)
from studio.codex.sandbox import (
    run_in_sandbox,
    sandbox_image,
    sandbox_info,
)
from studio.config import settings_set
from studio.mcp.server import handle_tool_call, process_mcp_request


class TestAgentorIntegration(unittest.TestCase):
    """Tester för Agentor-funktionerna i Ollama Studio."""

    def test_strip_think_tags(self):
        # Standard <think>
        text1 = "<think>Låt mig fundera på filstrukturen...</think>\nTOOL read_file {\"path\": \"main.py\"}"
        self.assertEqual(strip_think_tags(text1), "TOOL read_file {\"path\": \"main.py\"}")

        # Gemma 4 channel thought
        text2 = "<|channel>thought\nJag borde undersöka app.py först<channel|>\nTOOL list_dir {\"path\": \".\"}"
        self.assertEqual(strip_think_tags(text2), "TOOL list_dir {\"path\": \".\"}")

        # Ingen tanke
        text3 = "Vanlig text utan tankar"
        self.assertEqual(strip_think_tags(text3), "Vanlig text utan tankar")

    def test_recover_garbled_tool_args(self):
        # Saknad avslutande klammer
        args1 = recover_garbled_tool_args("read_file", '{"path": "app.py"')
        self.assertEqual(args1, {"path": "app.py"})

        # Heuristisk nyckel:värde
        args2 = recover_garbled_tool_args("run_command", 'cmd: "pytest -v"')
        self.assertEqual(args2.get("cmd"), "pytest -v")

        # Fallback single-argument för search
        args3 = recover_garbled_tool_args("search", 'parameter="def calculate"')
        self.assertEqual(args3.get("query"), "def calculate")

    def test_parse_tool_call_with_thinking_and_unclosed_json(self):
        # Modell som både tänker och råkar klippa sista klammern
        raw = (
            "<think>Jag behöver köra testerna nu.</think>\n"
            "TOOL run_command {\"cmd\": \"pytest tests/test_core.py\""
        )
        call = parse_tool_call(raw)
        self.assertIsNotNone(call)
        self.assertEqual(call["name"], "run_command")
        self.assertEqual(call["args"], {"cmd": "pytest tests/test_core.py"})

    def test_sandbox_info_and_defaults(self):
        info = sandbox_info()
        self.assertIn("enabled", info)
        self.assertIn("available", info)
        self.assertIn("image", info)
        self.assertIn("status_text", info)
        self.assertEqual(sandbox_image(), "python:3.12-slim")

    @patch("studio.codex.sandbox.docker_available", return_value=False)
    def test_run_in_sandbox_when_docker_missing(self, mock_docker):
        ok, msg = run_in_sandbox(["pytest"], cwd=".")
        self.assertFalse(ok)
        self.assertIn("Docker daemon hittades inte", msg)

    @patch("studio.codex.sandbox.docker_available", return_value=True)
    @patch("studio.codex.sandbox.run_killable")
    def test_run_in_sandbox_calls_docker(self, mock_subp, mock_docker):
        mock_proc = MagicMock()
        mock_proc.returncode = 0
        mock_proc.stdout = "All tests passed!"
        mock_proc.stderr = ""
        mock_proc.truncated = False
        mock_subp.return_value = mock_proc

        ok, msg = run_in_sandbox(["pytest"], cwd=".", timeout=60)
        self.assertTrue(ok)
        self.assertIn("All tests passed!", msg)
        self.assertIn("[sandbox: python:3.12-slim]", msg)

        # Verifiera att run_killable kallades med docker och begränsad output_cap (Issue #222)
        cmd_args = mock_subp.call_args[0][0]
        self.assertEqual(cmd_args[0], "docker")
        self.assertIn("-w", cmd_args)
        self.assertIn("/workspace", cmd_args)
        self.assertGreater(mock_subp.call_args[1].get("output_cap", 0), 0)

    @patch("studio.codex.sandbox.docker_available", return_value=True)
    @patch("studio.codex.sandbox.run_killable")
    def test_sandbox_refuses_to_mount_cwd_outside_allowed_root(self, mock_subp, mock_docker):
        """Issue #119: cwd från anroparen får inte montera en godtycklig värdkatalog."""
        with tempfile.TemporaryDirectory() as allowed, tempfile.TemporaryDirectory() as outside:
            ok, msg = run_in_sandbox(["ls"], cwd=outside, allowed_root=allowed)
        self.assertFalse(ok)
        self.assertIn("utanf", msg.lower())
        mock_subp.assert_not_called()

    @patch("studio.codex.sandbox.docker_available", return_value=True)
    @patch("studio.codex.sandbox.run_killable")
    def test_sandbox_accepts_cwd_inside_allowed_root(self, mock_subp, mock_docker):
        proc = MagicMock()
        proc.returncode = 0
        proc.stdout, proc.stderr = "ok", ""
        proc.truncated = False
        mock_subp.return_value = proc
        with tempfile.TemporaryDirectory() as allowed:
            ok, msg = run_in_sandbox(["ls"], cwd=allowed, allowed_root=allowed)
        self.assertTrue(ok)
        self.assertIn("ok", msg)

    @patch("studio.codex.sandbox.docker_available", return_value=True)
    @patch("studio.codex.sandbox.run_killable")
    def test_sandbox_command_tokens_are_not_docker_flags(self, mock_subp, mock_docker):
        """Issue #118: tokens hamnar efter image och tolkas som containerkommandon."""
        proc = MagicMock()
        proc.returncode = 0
        proc.stdout, proc.stderr = "", ""
        proc.truncated = False
        mock_subp.return_value = proc
        with tempfile.TemporaryDirectory() as allowed:
            run_in_sandbox(["--privileged", "ls"], cwd=allowed, allowed_root=allowed)
        cmd = mock_subp.call_args[0][0]
        self.assertGreater(cmd.index("--privileged"), cmd.index(sandbox_image()))

    def test_mcp_run_command_stays_on_allowlist(self):
        """Issue #114: MCP får aldrig köra via force=True eller en shell."""
        with tempfile.TemporaryDirectory() as ws:
            old_db = config.DB_PATH
            config.DB_PATH = os.path.join(ws, "mcp_test.db")
            try:
                config.db_init()
                settings_set({"code_workspace": ws, "code_enabled": True,
                              "code_run_enabled": True, "code_permission": "full"})
                out = handle_tool_call("codex_run_command", {"cmd": "pytest; rm -rf /"})
            finally:
                config.DB_PATH = old_db
        self.assertIn("not allowed", out.lower())

    def test_mcp_read_file_rejects_workspace_traversal(self):
        """Issue #115: MCP-filverktygen går genom samma path-jail som Codex."""
        with tempfile.TemporaryDirectory() as ws:
            old_db = config.DB_PATH
            config.DB_PATH = os.path.join(ws, "mcp_test.db")
            try:
                config.db_init()
                settings_set({"code_workspace": ws, "code_enabled": True})
                with self.assertRaises(ValueError):
                    handle_tool_call("codex_read_file", {"path": "../../../../etc/passwd"})
            finally:
                config.DB_PATH = old_db

    @patch("studio.mcp.server.setting_bool", return_value=True)
    def test_mcp_initialize(self, _enabled):
        req = json.dumps({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {}
        }).encode("utf-8")
        res = process_mcp_request(req)
        self.assertEqual(res["jsonrpc"], "2.0")
        self.assertEqual(res["id"], 1)
        self.assertEqual(res["result"]["serverInfo"]["name"], "ollama-studio")
        self.assertIn("tools", res["result"]["capabilities"])

    @patch("studio.mcp.server.setting_bool", return_value=True)
    def test_mcp_tools_list(self, _enabled):
        req = json.dumps({
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/list",
            "params": {}
        }).encode("utf-8")
        res = process_mcp_request(req)
        tools = res["result"]["tools"]
        tool_names = [t["name"] for t in tools]
        self.assertIn("ollama_list_models", tool_names)
        self.assertIn("codex_workspace_info", tool_names)
        self.assertIn("codex_read_file", tool_names)
        self.assertIn("codex_edit_file", tool_names)
        self.assertIn("codex_run_command", tool_names)
        self.assertIn("gitlab_create_issue", tool_names)

    @patch("studio.mcp.server.setting_bool", return_value=True)
    def test_mcp_tool_call_workspace_info(self, _enabled):
        req = json.dumps({
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "codex_workspace_info",
                "arguments": {}
            }
        }).encode("utf-8")
        res = process_mcp_request(req)
        content = res["result"]["content"][0]["text"]
        parsed = json.loads(content)
        self.assertIn("workspace_root", parsed)
        self.assertIn("sandbox", parsed)


if __name__ == "__main__":
    unittest.main()
