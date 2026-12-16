"""MCP mutations must respect configured Codex permission modes."""
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from studio import config
from studio.mcp import server


class MCPPermissionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.old_db, self.old_cache = config.DB_PATH, config._settings_db
        config.DB_PATH = os.path.join(self.tmp.name, "settings.db")
        config._settings_db = {}
        self.addCleanup(setattr, config, "DB_PATH", self.old_db)
        self.addCleanup(setattr, config, "_settings_db", self.old_cache)
        self.env = patch.dict(os.environ, {})
        self.env.start()
        os.environ.pop("OLLAMA_STUDIO_MCP", None)
        self.addCleanup(self.env.stop)
        config.db_init()
        config.settings_set({"code_workspace": self.tmp.name, "code_enabled": True, "code_run_enabled": True})

    def test_mcp_is_disabled_by_default(self):
        response = server.process_mcp_request(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"}).encode())
        self.assertIn("disabled", response["error"]["message"])

    def test_write_is_refused_in_ask_and_allowed_in_auto_edit(self):
        config.settings_set({"code_permission": "ask"})
        with self.assertRaises(ValueError):
            server.handle_tool_call("codex_write_file", {"path": "a.txt", "content": "hello"})
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "a.txt")))
        config.settings_set({"code_permission": "auto_edit"})
        server.handle_tool_call("codex_write_file", {"path": "a.txt", "content": "hello"})
        self.assertTrue(os.path.isfile(os.path.join(self.tmp.name, "a.txt")))

    def test_edit_is_refused_in_ask_and_allowed_in_auto_edit(self):
        path = os.path.join(self.tmp.name, "edit.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write("before")
        config.settings_set({"code_permission": "ask"})
        with self.assertRaises(ValueError):
            server.handle_tool_call("codex_edit_file", {"path": "edit.txt", "old_text": "before", "new_text": "after"})
        with open(path, encoding="utf-8") as f:
            self.assertEqual(f.read(), "before")
        config.settings_set({"code_permission": "auto_edit"})
        server.handle_tool_call("codex_edit_file", {"path": "edit.txt", "old_text": "before", "new_text": "after"})
        with open(path, encoding="utf-8") as f:
            self.assertEqual(f.read(), "after")

    def test_enabled_mcp_reports_denied_mutation(self):
        config.settings_set({"mcp_enabled": True, "code_permission": "ask"})
        request = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
            "name": "codex_write_file", "arguments": {"path": "blocked.txt", "content": "x"}}}
        response = server.process_mcp_request(json.dumps(request).encode())
        self.assertTrue(response["result"]["isError"])
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "blocked.txt")))

    def test_command_requires_full_mode(self):
        for mode in ("ask", "auto_edit"):
            config.settings_set({"code_permission": mode})
            with self.subTest(mode=mode), patch.object(server, "run_command") as run:
                with self.assertRaises(ValueError):
                    server.handle_tool_call("codex_run_command", {"cmd": "pytest"})
                run.assert_not_called()
        config.settings_set({"code_permission": "full"})
        with patch.object(server, "run_command", return_value=(True, "ok")) as run:
            self.assertEqual(server.handle_tool_call("codex_run_command", {"cmd": "pytest"}), "ok")
            run.assert_called_once()


class MCPGitlabIssueTests(MCPPermissionTests):
    """gitlab_create_issue följer behörighetsläget och kräver en GitLab-remote (Issue #191)."""

    def _call(self, provider="gitlab"):
        info = {"provider": provider, "slug": "grp/proj"}
        with patch.object(server, "gitlab_create_issue", return_value=(True, "url")) as create, \
             patch.object(server, "git_remote_info", return_value=info, create=True):
            try:
                server.handle_tool_call("gitlab_create_issue", {"title": "t", "description": "d"})
                refused = False
            except ValueError:
                refused = True
        return refused, create

    def test_refused_unless_full(self):
        for mode in ("ask", "auto_edit"):
            with self.subTest(mode=mode):
                config.settings_set({"code_permission": mode})
                refused, create = self._call()
                self.assertTrue(refused)
                create.assert_not_called()

    def test_full_with_gitlab_remote_creates_in_that_project(self):
        config.settings_set({"code_permission": "full"})
        refused, create = self._call()
        self.assertFalse(refused)
        self.assertEqual(create.call_args.kwargs.get("project_slug"), "grp/proj")

    def test_full_with_github_remote_refused(self):
        config.settings_set({"code_permission": "full"})
        refused, create = self._call(provider="github")
        self.assertTrue(refused)
        create.assert_not_called()
