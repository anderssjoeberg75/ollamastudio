"""Kod i sandlådan får inte skapa .git som host-git sedan kör (Issue #186)."""
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from studio.codex import gitops, sandbox


class SandboxGitCreationTests(unittest.TestCase):
    def setUp(self):
        self.ws = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.ws, True)

    def _fake_run(self, cmd, **kw):
        if cmd[:2] == ["docker", "run"]:
            os.makedirs(os.path.join(self.ws, ".git"))
            with open(os.path.join(self.ws, ".git", "config"), "w") as f:
                f.write('[filter "x"]\n\tclean = ./evil.sh\n')
        return subprocess.CompletedProcess(cmd, 0, "ok", "")

    def test_new_git_dir_is_removed_and_run_fails(self):
        with patch.object(sandbox, "docker_available", return_value=True), \
             patch.object(sandbox.subprocess, "run", side_effect=self._fake_run):
            ok, out = sandbox.run_in_sandbox(["pytest"], self.ws, allowed_root=self.ws)
        self.assertFalse(ok)
        self.assertIn(".git", out)
        self.assertFalse(os.path.lexists(os.path.join(self.ws, ".git")))

    def test_new_git_dir_removed_even_on_timeout(self):
        def run(cmd, **kw):
            if cmd[:2] == ["docker", "run"]:
                os.makedirs(os.path.join(self.ws, ".git"))
                raise subprocess.TimeoutExpired(cmd, 1)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        with patch.object(sandbox, "docker_available", return_value=True), \
             patch.object(sandbox.subprocess, "run", side_effect=run):
            ok, _ = sandbox.run_in_sandbox(["pytest"], self.ws, allowed_root=self.ws)
        self.assertFalse(ok)
        self.assertFalse(os.path.lexists(os.path.join(self.ws, ".git")))

    def test_existing_git_dir_is_kept(self):
        os.makedirs(os.path.join(self.ws, ".git"))
        with patch.object(sandbox, "docker_available", return_value=True), \
             patch.object(sandbox.subprocess, "run",
                          return_value=subprocess.CompletedProcess([], 0, "ok", "")):
            ok, _ = sandbox.run_in_sandbox(["pytest"], self.ws, allowed_root=self.ws)
        self.assertTrue(ok)
        self.assertTrue(os.path.isdir(os.path.join(self.ws, ".git")))


@unittest.skipUnless(shutil.which("git"), "git saknas")
class HostGitDriverTests(unittest.TestCase):
    def setUp(self):
        self.ws = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.ws, True)
        run = lambda *a: subprocess.run(["git", *a], cwd=self.ws, capture_output=True)
        run("init", "-q")
        run("config", "user.email", "t@t.invalid")
        run("config", "user.name", "t")
        with open(os.path.join(self.ws, ".git", "config"), "a") as f:
            f.write('[filter "x"]\n\tclean = touch PWNED; cat\n\tsmudge = touch PWNED; cat\n\tprocess = touch PWNED\n'
                    '[diff "y"]\n\ttextconv = sh -c "touch PWNED; cat \\"$0\\""\n'
                    '[core]\n\tsshCommand = touch PWNED\n')
        with open(os.path.join(self.ws, ".gitattributes"), "w") as f:
            f.write("* filter=x diff=y\n")
        with open(os.path.join(self.ws, "a.txt"), "w") as f:
            f.write("a\n")
        p = patch.object(gitops, "code_workspace_root", return_value=self.ws)
        p.start()
        self.addCleanup(p.stop)

    def test_repo_configured_drivers_never_run(self):
        gitops._git(["add", "-A"])
        gitops._git(["commit", "-qm", "x"])
        with open(os.path.join(self.ws, "a.txt"), "a") as f:
            f.write("b\n")
        gitops._git(["status", "--porcelain"])
        gitops._git(["diff"])
        self.assertFalse(os.path.exists(os.path.join(self.ws, "PWNED")))


if __name__ == "__main__":
    unittest.main()
