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
