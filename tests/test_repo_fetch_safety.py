"""Fetching an existing clone must not touch the wrong branch or repo (#126, #134, #135)."""
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from studio.codex import github, gitlab

HAS_GIT = shutil.which("git") is not None


def _run(cwd, *args):
    env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", HOME=cwd,
               GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, env=env).stdout.strip()


@unittest.skipUnless(HAS_GIT, "git is not installed")
class ExistingCloneUpdateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        seed = os.path.join(self.tmp, "seed")
        os.mkdir(seed)
        _run(seed, "init", "-q", "-b", "main")
        with open(os.path.join(seed, "README.md"), "w") as f:
            f.write("main\n")
        _run(seed, "add", ".")
        _run(seed, "commit", "-qm", "main")
        _run(seed, "checkout", "-qb", "feature")
        with open(os.path.join(seed, "f.txt"), "w") as f:
            f.write("feature\n")
        _run(seed, "add", ".")
        _run(seed, "commit", "-qm", "feature")
        self.upstream = os.path.join(self.tmp, "up.git")
        _run(self.tmp, "clone", "-q", "--bare", seed, self.upstream)
        self.clone = os.path.join(self.tmp, "clone")
        _run(self.tmp, "clone", "-q", "--depth", "50", "--branch", "feature", "file://" + self.upstream, self.clone)
        self.url = "file://" + self.upstream

    def _update(self, branch):
        return github._update_existing_clone(self.clone, self.url, "o/r", branch, None, lambda t: t or "")

    def test_switching_branch_does_not_fast_forward_it_to_another_branch(self):
        ok, msg, _ = self._update("main")
        self.assertTrue(ok, msg)
        self.assertEqual(_run(self.clone, "rev-parse", "--abbrev-ref", "HEAD"), "main")
        self.assertEqual(_run(self.clone, "rev-parse", "main"), _run(self.upstream, "rev-parse", "main"))

    def test_option_like_or_file_branch_is_refused_and_keeps_local_changes(self):
        with open(os.path.join(self.clone, "README.md"), "w") as f:
            f.write("local edit\n")
        for branch in ("-f", "README.md", "--orphan=x"):
            with self.subTest(branch=branch):
                ok, _, _ = self._update(branch)
                self.assertFalse(ok)
                with open(os.path.join(self.clone, "README.md")) as f:
                    self.assertEqual(f.read(), "local edit\n")
                self.assertEqual(_run(self.clone, "rev-parse", "--abbrev-ref", "HEAD"), "feature")

    def test_missing_branch_reports_failure(self):
        ok, _, _ = self._update("does-not-exist")
        self.assertFalse(ok)
        self.assertEqual(_run(self.clone, "rev-parse", "--abbrev-ref", "HEAD"), "feature")

    def test_other_origin_is_left_alone(self):
        marker = os.path.join(self.clone, "unpushed.txt")
        with open(marker, "w") as f:
            f.write("x")
        ok, msg, _ = github._update_existing_clone(self.clone, "https://example.invalid/other/repo.git",
                                                    "other/repo", "", None, lambda t: t or "")
        self.assertFalse(ok)
        self.assertTrue(os.path.exists(marker))
        self.assertEqual(_run(self.clone, "remote", "get-url", "origin"), self.url)


class CloneDirectoryTests(unittest.TestCase):
    def test_directory_names_include_the_host(self):
        self.assertNotEqual(github.repo_dir_name("a/b"), github.repo_dir_name("a/b", host="gitlab.x"))
        self.assertNotEqual(github.repo_dir_name("a/b", host="gitlab.x"),
                            github.repo_dir_name("a/b", host="attacker.test"))

    def test_gitlab_fetch_uses_host_specific_directory(self):
        settings = {"gitlab_url": "https://gitlab.example.com", "gitlab_token": "tok"}
        with tempfile.TemporaryDirectory() as root, \
                patch.object(gitlab, "setting_str", side_effect=lambda k: settings.get(k, "")), \
                patch.object(gitlab, "git_available", return_value=True), \
                patch.object(gitlab, "code_repos_root", return_value=root), \
                patch.object(gitlab, "_git", return_value=(1, "", "fail")) as git:
            gitlab.gitlab_fetch_repo("a/b")
        clone = next(c for c in git.call_args_list if c.args[0][0] == "clone")
        self.assertTrue(clone.args[0][-1].endswith(github.repo_dir_name("a/b", host="gitlab.example.com")))


class GitLabTokenScopeTests(unittest.TestCase):
    def _clone_env(self, target, base="https://gitlab.example.com"):
        settings = {"gitlab_url": base, "gitlab_token": "tok"}
        with tempfile.TemporaryDirectory() as root, \
                patch.object(gitlab, "setting_str", side_effect=lambda k: settings.get(k, "")), \
                patch.object(gitlab, "git_available", return_value=True), \
                patch.object(gitlab, "code_repos_root", return_value=root), \
                patch.object(gitlab, "_git", return_value=(1, "", "fail")) as git:
            gitlab.gitlab_fetch_repo(target)
        clone = [c for c in git.call_args_list if c.args[0][0] == "clone"]
        return clone[0].kwargs.get("extra_env") if clone else "no-clone"

    def test_token_is_not_sent_to_other_hosts_or_downgraded(self):
        self.assertIsNone(self._clone_env("http://attacker.test/x/y.git"))
        self.assertIsNone(self._clone_env("http://gitlab.example.com/x/y.git"))
        self.assertIsNone(self._clone_env("https://gitlab.example.com:8443/x/y.git"))

    def test_token_is_scoped_to_the_configured_host(self):
        env = self._clone_env("x/y")
        self.assertTrue(env)
        self.assertEqual(env["GIT_CONFIG_KEY_0"], "http.https://gitlab.example.com/.extraHeader")

    def test_slug_without_configured_base_has_no_fallback_host(self):
        for base in ("", "gitlab.example.com"):
            with self.subTest(base=base), patch.object(gitlab, "setting_str", return_value=base):
                self.assertIsNone(gitlab.parse_gitlab_target("a/b")[3])
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for rel in ("studio/codex/gitlab.py", "studio/web/assets/app.js", "studio/web/assets/page.html"):
            with self.subTest(rel=rel), open(os.path.join(root, rel), encoding="utf-8") as f:
                self.assertNotIn("gitlab.andrix.se", f.read())


if __name__ == "__main__":
    unittest.main()
