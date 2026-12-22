"""TDD-tester för Batch 1: #213, #214, #236/#210, #250, #252, #253, #254."""
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from studio import config, websearch
from studio.codex import gitops, permissions, proc, protocol


class Batch1SecurityAndBugTests(unittest.TestCase):
    # #250: empty host binds all interfaces and must NOT be treated as loopback
    def test_empty_host_is_not_loopback(self):
        self.assertFalse(config._host_is_loopback(""))
        self.assertFalse(config._host_is_loopback("   "))
        self.assertTrue(config._host_is_loopback("127.0.0.1"))
        self.assertTrue(config._host_is_loopback("::1"))
        self.assertTrue(config._host_is_loopback("localhost"))

    # #252: html_to_text must run in linear time without ReDoS on large pathological HTML
    def test_html_to_text_no_redos_on_unclosed_blocks(self):
        payload = "<script>" + ("a " * 100000) + "<style>" + ("b " * 100000) + "<p>Hello World</p>"
        t0 = time.monotonic()
        out = websearch.html_to_text(payload)
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 2.0, f"html_to_text took too long ({elapsed:.2f}s)")
        self.assertIsInstance(out, str)

    # #254: run_killable must not raise UnicodeDecodeError on non-UTF-8 bytes
    def test_run_killable_handles_non_utf8_output(self):
        res = proc.run_killable(
            [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'ok\\xe9\\xff')"],
            timeout=10,
        )
        self.assertEqual(res.returncode, 0)
        self.assertIn("ok", res.stdout)

    # #214: headless run with policy run=False must deny even allowlisted commands
    def test_headless_policy_run_false_denies_allowlisted_command(self):
        ctx = permissions.AgentRun(lambda *a, **kw: None, headless=True, policy={"run": False, "git": False})
        with patch("studio.codex.protocol.code_run_enabled", return_value=True), \
             patch("studio.codex.protocol.code_run_allowed", return_value=True), \
             patch("studio.codex.protocol.run_command") as mock_run:
            text, meta = protocol.agent_tool_exec("run_command", {"cmd": "pytest"}, ctx)
        mock_run.assert_not_called()
        self.assertTrue(meta.get("denied"))

    # #253 & #213: git_diff_text works normally AND ignores diff.external + submodules
    def test_git_diff_works_and_blocks_external_diff_and_submodules(self):
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["git", "init", "-q"], cwd=tmp, check=True)
            subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=tmp, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=tmp, check=True)
            f = os.path.join(tmp, "a.py")
            with open(f, "w", encoding="utf-8") as fh:
                fh.write("x = 1\n")
            subprocess.run(["git", "add", "a.py"], cwd=tmp, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=tmp, check=True)
            with open(f, "w", encoding="utf-8") as fh:
                fh.write("x = 2\n")
            marker = os.path.join(tmp, "pwned")
            subprocess.run(["git", "config", "diff.external", f"touch {marker}"], cwd=tmp, check=True)

            with patch.object(gitops, "code_workspace_root", return_value=tmp):
                diff = gitops.git_diff_text()

            self.assertIn("+x = 2", diff)
            self.assertNotIn("ERROR:", diff)
            self.assertFalse(os.path.exists(marker))
            self.assertIn("diff.ignoreSubmodules=all", gitops._GIT_HARDEN)
            self.assertIn("submodule.recurse=false", gitops._GIT_HARDEN)

    # #236 / #210: GET /mcp must require authentication when TOKEN is set
    def test_get_mcp_requires_auth_when_token_set(self):
        from studio.web import server as web_server
        import io

        class FakeHandler(web_server.Handler):
            def __init__(self):
                self.path = "/mcp"
                self.headers = {"Host": "127.0.0.1:8080"}
                self.sent = {}
            def _send_json(self, data, code=200):
                self.sent = {"code": code, "data": data}
            def _host_ok(self):
                return True

        h = FakeHandler()
        with patch("studio.web.base.TOKEN", "secret-token"):
            h._handle_get()
        self.assertEqual(h.sent.get("code"), 401)


if __name__ == "__main__":
    unittest.main()
