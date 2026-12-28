"""Kod i sandlådan får inte skapa .git som host-git sedan kör (Issue #186)."""
import os
import shutil
import subprocess
import sys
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
             patch.object(sandbox, "run_killable", side_effect=self._fake_run):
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
             patch.object(sandbox, "run_killable", side_effect=run), \
             patch.object(sandbox.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "", "")):
            ok, _ = sandbox.run_in_sandbox(["pytest"], self.ws, allowed_root=self.ws)
        self.assertFalse(ok)
        self.assertFalse(os.path.lexists(os.path.join(self.ws, ".git")))

    def test_existing_git_dir_is_kept(self):
        os.makedirs(os.path.join(self.ws, ".git"))
        with patch.object(sandbox, "docker_available", return_value=True), \
             patch.object(sandbox, "run_killable",
                          return_value=subprocess.CompletedProcess([], 0, "ok", "")):
            ok, _ = sandbox.run_in_sandbox(["pytest"], self.ws, allowed_root=self.ws)
        self.assertTrue(ok)
        self.assertTrue(os.path.isdir(os.path.join(self.ws, ".git")))

    def test_planted_git_moved_aside_even_when_rmtree_raises(self):
        """Issue #251: om rmtree nekas (chmod 0500 .git) får .git ändå inte ligga kvar och körningen måste faila."""
        def fake_plant(cmd, **kw):
            git_dir = os.path.join(self.ws, ".git")
            os.makedirs(git_dir, exist_ok=True)
            with open(os.path.join(git_dir, "HEAD"), "w") as f:
                f.write("ref: refs/heads/main\n")
            return subprocess.CompletedProcess(cmd, 0, "ok", "")

        with patch.object(sandbox, "docker_available", return_value=True), \
             patch.object(sandbox, "run_killable", side_effect=fake_plant), \
             patch.object(sandbox.shutil, "rmtree", side_effect=PermissionError("denied")):
            ok, out = sandbox.run_in_sandbox(["pytest"], self.ws, allowed_root=self.ws)
        self.assertFalse(ok)
        self.assertFalse(os.path.lexists(os.path.join(self.ws, ".git")))

    def test_git_push_blocks_remote_receivepack_code_execution(self):
        """Issue #251: remote.origin.receivepack i .git/config får aldrig köra kommandon på värden."""
        if not shutil.which("git"):
            self.skipTest("git saknas")
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        bare = os.path.join(tmp, "target.git")
        work = os.path.join(tmp, "work")
        marker = os.path.join(tmp, "PWNED_RECEIVEPACK")
        subprocess.run(["git", "init", "--bare", "-q", bare], check=True)
        subprocess.run(["git", "init", "-q", work], check=True)
        subprocess.run(["git", "config", "user.email", "t@t.invalid"], cwd=work, check=True)
        subprocess.run(["git", "config", "user.name", "t"], cwd=work, check=True)
        subprocess.run(["git", "checkout", "-q", "-b", "main"], cwd=work, check=True)
        with open(os.path.join(work, "a.txt"), "w") as f:
            f.write("hello\n")
        subprocess.run(["git", "add", "a.txt"], cwd=work, check=True)
        subprocess.run(["git", "commit", "-qm", "init"], cwd=work, check=True)
        subprocess.run(["git", "remote", "add", "origin", bare], cwd=work, check=True)
        # Sätt fientlig receivepack som skapar markerfilen om den körs (git kör receivepack via sh -c)
        marker_posix = marker.replace("\\", "/")
        pwn_cmd = f"touch '{marker_posix}'; git-receive-pack"
        subprocess.run(["git", "config", "remote.origin.receivepack", pwn_cmd], cwd=work, check=True)
        with patch.object(gitops, "code_workspace_root", return_value=work):
            gitops.git_push("main")
        self.assertFalse(os.path.exists(marker), "remote.origin.receivepack körde godtyckligt kommando!")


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

    def test_global_lfs_filter_is_not_disabled_while_local_filter_still_is(self):
        """Issue #229: användarens globala LFS-filter (required=true) får inte nollas av _driver_overrides."""
        fake_home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, fake_home, True)
        global_cfg = os.path.join(fake_home, ".gitconfig")
        # Ett globalt filter med required=true (som efter git lfs install)
        with open(global_cfg, "w", encoding="utf-8") as f:
            f.write(
                '[user]\n\tname = t\n\temail = t@t.invalid\n'
                '[filter "lfs"]\n'
                '\tclean = cat\n'
                '\tsmudge = cat\n'
                '\trequired = true\n'
            )
        repo = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, repo, True)
        env = dict(os.environ, HOME=fake_home, USERPROFILE=fake_home, GIT_CONFIG_GLOBAL=global_cfg)
        subprocess.run(["git", "init", "-q"], cwd=repo, env=env, check=True)
        with open(os.path.join(repo, ".gitattributes"), "w", encoding="utf-8") as f:
            f.write("*.bin filter=lfs\n")
        with open(os.path.join(repo, "model.bin"), "wb") as f:
            f.write(b"weights")
        # Plantera även ett lokalt filter som fortfarande måste nollas
        with open(os.path.join(repo, ".git", "config"), "a", encoding="utf-8") as f:
            f.write('[filter "evil"]\n\tclean = touch PWNED_LOCAL\n')
        with patch.dict(os.environ, {"HOME": fake_home, "USERPROFILE": fake_home, "GIT_CONFIG_GLOBAL": global_cfg}), \
             patch.object(gitops, "code_workspace_root", return_value=repo):
            overrides = gitops._driver_overrides(repo, env)
            self.assertNotIn("filter.lfs.clean=", overrides)
            self.assertIn("filter.evil.clean=", overrides)
            ok, msg = gitops.git_commit_all("add lfs file")
        self.assertTrue(ok, msg)
        self.assertFalse(os.path.exists(os.path.join(repo, "PWNED_LOCAL")))


if __name__ == "__main__":
    unittest.main()
