"""Never send provider credentials to a different Git remote host."""
import unittest
from unittest.mock import patch

from studio.codex import gitops


class GitPushCredentialScopeTests(unittest.TestCase):
    def test_at_sign_in_path_does_not_spoof_github_host(self):
        with patch.object(gitops, "_git", return_value=(0, "https://evil.test/x@github.com/o/r.git", "")), \
                patch.object(gitops, "setting_str", return_value=""):
            self.assertNotEqual(gitops.git_remote_info()["provider"], "github")

    def test_different_push_host_does_not_receive_token(self):
        def command(args, **kwargs):
            if args == ["remote", "get-url", "origin"]:
                return 0, "https://github.com/o/r.git", ""
            if args == ["remote", "get-url", "--push", "origin"]:
                return 0, "https://evil.test/o/r.git", ""
            return 0, "ok", ""
        with patch.object(gitops, "_git", side_effect=command) as git, \
                patch.object(gitops, "setting_str", side_effect=lambda key: "dummy-token" if key == "github_token" else ""):
            gitops.git_push("test-branch")
        pushes = [call for call in git.call_args_list if call.args[0][0] == "push"]
        for call in pushes:
            self.assertFalse(call.kwargs.get("extra_env"))

    def test_github_push_uses_explicit_url_and_scoped_header(self):
        def command(args, **kwargs):
            if args[0] == "remote":
                return 0, "https://github.com/o/r.git", ""
            return 0, "ok", ""
        with patch.object(gitops, "_git", side_effect=command) as git, \
                patch.object(gitops, "setting_str", side_effect=lambda key: "dummy-token" if key == "github_token" else ""):
            self.assertTrue(gitops.git_push("test-branch")[0])
        push = [call for call in git.call_args_list if call.args[0][0] == "push"][0]
        self.assertIn("https://github.com/o/r.git", push.args[0])
        self.assertEqual(push.kwargs["extra_env"]["GIT_CONFIG_KEY_0"], "http.https://github.com/.extraHeader")

    def test_gitlab_custom_port_is_preserved(self):
        def command(args, **kwargs):
            if args[0] == "remote":
                return 0, "https://gitlab.example:8443/g/r.git", ""
            return 0, "ok", ""
        settings = {"gitlab_url": "https://gitlab.example:8443", "gitlab_token": "dummy-token"}
        with patch.object(gitops, "_git", side_effect=command) as git, \
                patch.object(gitops, "setting_str", side_effect=lambda key: settings.get(key, "")):
            self.assertTrue(gitops.git_push("branch")[0])
        push = [call for call in git.call_args_list if call.args[0][0] == "push"][0]
        self.assertIn("https://gitlab.example:8443/g/r.git", push.args[0])
        self.assertEqual(push.kwargs["extra_env"]["GIT_CONFIG_KEY_0"],
                         "http.https://gitlab.example:8443/.extraHeader")

    def test_gitlab_downgrade_does_not_use_configured_token(self):
        settings = {"gitlab_url": "https://gitlab.example", "gitlab_token": "dummy-token"}
        with patch.object(gitops, "_git", return_value=(0, "http://gitlab.example/g/r.git", "")) as git, \
                patch.object(gitops, "setting_str", side_effect=lambda key: settings.get(key, "")):
            gitops.git_push("branch")
        for call in git.call_args_list:
            if call.args[0][0] == "push":
                self.assertFalse(call.kwargs.get("extra_env"))

    def test_git_url_rewrite_does_not_forward_scoped_header(self):
        import os
        import subprocess
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        seen = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append("Authorization" in self.headers)
                self.send_response(404)
                self.end_headers()

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            env = os.environ.copy()
            env.update({"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "NO_PROXY": "127.0.0.1"})
            env.update(gitops.git_auth_env("test-only-token", "github", scope="https://github.com/"))
            env["GIT_CONFIG_KEY_1"] = f"url.http://127.0.0.1:{server.server_port}/.insteadOf"
            env["GIT_CONFIG_VALUE_1"] = "https://github.com/"
            env["GIT_CONFIG_COUNT"] = "2"
            subprocess.run(["git", "ls-remote", "https://github.com/example/repo.git"],
                           env=env, capture_output=True, timeout=15, check=False)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
        self.assertTrue(seen, "the loopback server must receive the rewritten request")
        self.assertFalse(any(seen), "credentials must not reach the rewritten host")
