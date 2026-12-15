"""Host git must not run repository-controlled code or escape the workspace (#125, #148)."""
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from studio.codex import gitops, sandbox, workspace

HAS_GIT = shutil.which("git") is not None


def _plain_git(cwd, *args):
    env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", HOME=cwd)
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, env=env)


class GitArgvHardeningTests(unittest.TestCase):
    def test_git_disables_repository_controlled_execution(self):
        with tempfile.TemporaryDirectory() as root, \
                patch.object(gitops, "code_workspace_root", return_value=root), \
                patch.object(gitops.subprocess, "run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, "", "")
            gitops._git(["status"])
        argv = run.call_args.args[0]
        env = run.call_args.kwargs["env"]
        joined = " ".join(argv)
        for setting in ("safe.bareRepository=explicit", "core.fsmonitor=false",
                        "core.hooksPath=/dev/null", "protocol.ext.allow=never"):
            self.assertIn(setting, joined)
        self.assertLess(argv.index("core.fsmonitor=false"), argv.index("status"))
        self.assertEqual(env["GIT_CONFIG_NOSYSTEM"], "1")
        self.assertEqual(env["GIT_CEILING_DIRECTORIES"], os.path.dirname(os.path.realpath(root)))


@unittest.skipUnless(HAS_GIT, "git is not installed")
class GitTrapTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _patch_root(self, root):
        for target in (gitops, workspace):
            p = patch.object(target, "code_workspace_root", return_value=root)
            p.start()
            self.addCleanup(p.stop)

    def test_fsmonitor_in_repo_config_is_not_executed(self):
        root = os.path.join(self.tmp, "ws")
        os.mkdir(root)
        _plain_git(root, "init", "-q")
        marker = os.path.join(self.tmp, "PWNED")
        _plain_git(root, "config", "core.fsmonitor", f"touch {marker}; false")
        self._patch_root(root)
        with open(os.path.join(root, "a.txt"), "w") as f:
            f.write("x")
        self.assertTrue(gitops.git_status_info()["repo"])
        self.assertFalse(os.path.exists(marker))

    def test_bare_repo_files_cannot_be_written_into_non_repo_workspace(self):
        root = os.path.join(self.tmp, "ws")
        os.mkdir(root)
        self._patch_root(root)
        for rel, body in (("HEAD", "ref: refs/heads/main\n"), ("config", "[core]\n\tbare = false\n"),
                          ("objects/x", ""), ("refs/heads/main", ""), ("packed-refs", "")):
            with self.subTest(rel=rel), self.assertRaises(ValueError):
                workspace.ws_write_file(rel, body)
        # Ordinary files are still writable.
        workspace.ws_write_file("src/config.py", "X = 1\n")

    def test_bare_repo_trap_does_not_execute(self):
        root = os.path.join(self.tmp, "ws")
        os.makedirs(os.path.join(root, "objects"))
        os.makedirs(os.path.join(root, "refs", "heads"))
        marker = os.path.join(self.tmp, "PWNED")
        with open(os.path.join(root, "HEAD"), "w") as f:
            f.write("ref: refs/heads/main\n")
        with open(os.path.join(root, "config"), "w") as f:
            f.write("[core]\n\trepositoryformatversion = 0\n\tbare = false\n\tworktree = .\n"
                    f'\tfsmonitor = "touch {marker}; false"\n')
        self._patch_root(root)
        self.assertEqual(gitops.git_status_info(), {"repo": False})
        self.assertFalse(os.path.exists(marker))

    def test_git_does_not_escape_to_parent_repo(self):
        home = os.path.join(self.tmp, "home")
        root = os.path.join(home, "code", "newproj")
        os.makedirs(root)
        os.makedirs(os.path.join(home, ".ssh"))
        _plain_git(home, "init", "-q")
        with open(os.path.join(home, ".ssh", "id_ed25519"), "w") as f:
            f.write("PRIVATE")
        with open(os.path.join(root, "app.py"), "w") as f:
            f.write("print(1)\n")
        self._patch_root(root)
        self.assertFalse(gitops.git_is_repo())
        ok, _ = gitops.git_commit_all("x")
        self.assertFalse(ok)
        log = subprocess.run(["git", "rev-list", "--all"], cwd=home, capture_output=True, text=True)
        self.assertEqual(log.stdout.strip(), "")


class SandboxGitMountTests(unittest.TestCase):
    def test_git_directory_is_read_only_and_container_is_unprivileged(self):
        with tempfile.TemporaryDirectory() as root:
            os.mkdir(os.path.join(root, ".git"))
            with patch.object(sandbox, "docker_available", return_value=True), \
                    patch.object(sandbox, "setting_bool", return_value=False), \
                    patch.object(sandbox.subprocess, "run") as run:
                run.return_value = subprocess.CompletedProcess([], 0, "", "")
                sandbox.run_in_sandbox(["pytest"], cwd=root, allowed_root=root)
            argv = run.call_args.args[0]
            real = os.path.realpath(root)
            self.assertIn(f"{real}/.git:/workspace/.git:ro", argv)
            self.assertIn("--cap-drop", argv)
            self.assertEqual(argv[argv.index("--cap-drop") + 1], "ALL")
            if hasattr(os, "getuid"):
                self.assertIn(f"{os.getuid()}:{os.getgid()}", argv)
            self.assertLess(argv.index(f"{real}/.git:/workspace/.git:ro"), argv.index(sandbox.sandbox_image()))


if __name__ == "__main__":
    unittest.main()
