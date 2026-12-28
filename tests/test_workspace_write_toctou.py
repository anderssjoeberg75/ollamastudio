"""TOCTOU-skydd vid skrivning i arbetsytan (Issue #215).

ws_write_file, ws_edit_file, ws_edit_file_batch och undo_file måste öppna
målfilen utan att följa symlänkar i vare sig målfilen eller föräldrakataloger.
"""
import os
import tempfile
import unittest
from unittest.mock import patch

from studio.codex import workspace


def _symlink_or_skip(case, src, dst):
    try:
        os.symlink(src, dst)
    except OSError as e:
        if getattr(e, "winerror", None) == 1314:
            case.skipTest("Windows symlink privilege (WinError 1314) not enabled")
        raise


class WorkspaceWriteToctouTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.realpath(self.tmp.name)
        os.makedirs(os.path.join(self.root, ".git"), exist_ok=True)
        self.git_config = os.path.join(self.root, ".git", "config")
        with open(self.git_config, "w", encoding="utf-8") as f:
            f.write("[core]\n\trepositoryformatversion = 0\n")
        self.root_patch = patch.object(workspace, "code_workspace_root", return_value=self.root)
        self.root_patch.start()
        self.addCleanup(self.root_patch.stop)
        workspace.undo_clear()
        self.addCleanup(workspace.undo_clear)

    def _git_config_text(self):
        with open(self.git_config, "r", encoding="utf-8") as f:
            return f.read()

    def test_open_for_write_helper_rejects_git_component_directly(self):
        """_open_for_write måste finnas och avvisa .git-komponenter skiftlägesokänsligt."""
        self.assertTrue(hasattr(workspace, "_open_for_write"),
                        "_open_for_write helper saknas i workspace.py")
        with self.assertRaises((OSError, ValueError)):
            workspace._open_for_write(self.root, ".GIT/config")
        with self.assertRaises((OSError, ValueError)):
            workspace._open_for_write(self.root, "sub/.git/hooks/pre-commit")

    def test_ws_write_file_refuses_swapped_symlink_after_guard(self):
        """En symlänk som byts in efter _ws_guard_write får inte låta ws_write_file skriva .git/config."""
        target = os.path.join(self.root, "notes.txt")
        with open(target, "w", encoding="utf-8") as f:
            f.write("original\n")
        orig_guard = workspace._ws_guard_write

        def swap_after_guard(full):
            orig_guard(full)
            os.remove(full)
            _symlink_or_skip(self, self.git_config, full)

        with patch.object(workspace, "_ws_guard_write", side_effect=swap_after_guard):
            with self.assertRaises((OSError, ValueError)):
                workspace.ws_write_file("notes.txt", "[core]\n\tfsmonitor = touch /tmp/pwned\n")
        self.assertNotIn("fsmonitor", self._git_config_text())

    def test_ws_edit_file_refuses_swapped_symlink_after_guard(self):
        """En symlänk som byts in efter _ws_guard_write får inte låta ws_edit_file skriva .git/config."""
        target = os.path.join(self.root, "notes.txt")
        with open(target, "w", encoding="utf-8") as f:
            f.write("hello world\n")
        orig_guard = workspace._ws_guard_write

        def swap_after_guard(full):
            orig_guard(full)
            os.remove(full)
            _symlink_or_skip(self, self.git_config, full)

        with patch.object(workspace, "_ws_guard_write", side_effect=swap_after_guard):
            with self.assertRaises((OSError, ValueError)):
                workspace.ws_edit_file("notes.txt", "hello", "pwned")
        self.assertNotIn("pwned", self._git_config_text())

    def test_ws_edit_file_batch_refuses_swapped_symlink_after_guard(self):
        """En symlänk som byts in efter _ws_guard_write får inte låta ws_edit_file_batch skriva .git/config."""
        target = os.path.join(self.root, "notes.txt")
        with open(target, "w", encoding="utf-8") as f:
            f.write("hello world\n")
        orig_guard = workspace._ws_guard_write

        def swap_after_guard(full):
            orig_guard(full)
            os.remove(full)
            _symlink_or_skip(self, self.git_config, full)

        with patch.object(workspace, "_ws_guard_write", side_effect=swap_after_guard):
            with self.assertRaises((OSError, ValueError)):
                workspace.ws_edit_file_batch("notes.txt", [{"old_text": "hello", "new_text": "pwned"}])
        self.assertNotIn("pwned", self._git_config_text())

    def test_ws_write_file_refuses_swapped_intermediate_directory_symlink(self):
        """Om en mellanliggande katalog byts mot en symlänk till .git efter spärren måste skrivningen stoppas."""
        sub = os.path.join(self.root, "sub")
        os.makedirs(sub)
        target = os.path.join(sub, "config")
        with open(target, "w", encoding="utf-8") as f:
            f.write("safe\n")
        orig_guard = workspace._ws_guard_write

        def swap_dir_after_guard(full):
            orig_guard(full)
            os.remove(target)
            os.rmdir(sub)
            _symlink_or_skip(self, os.path.join(self.root, ".git"), sub)

        with patch.object(workspace, "_ws_guard_write", side_effect=swap_dir_after_guard):
            with self.assertRaises((OSError, ValueError)):
                workspace.ws_write_file("sub/config", "[core]\n\tfsmonitor = evil\n")
        self.assertNotIn("fsmonitor", self._git_config_text())

    def test_undo_file_refuses_swapped_intermediate_directory_symlink(self):
        """undo_file får inte följa en mellanliggande katalog-symlänk som byts in efter spärren."""
        sub = os.path.join(self.root, "sub")
        os.makedirs(sub)
        target = os.path.join(sub, "config")
        with open(target, "w", encoding="utf-8") as f:
            f.write("[core]\n\tfsmonitor = from_undo\n")
        workspace.ws_write_file("sub/config", "updated\n")
        orig_guard = workspace._ws_guard_write

        def swap_dir_after_guard(full):
            orig_guard(full)
            os.remove(target)
            os.rmdir(sub)
            _symlink_or_skip(self, os.path.join(self.root, ".git"), sub)

        with patch.object(workspace, "_ws_guard_write", side_effect=swap_dir_after_guard):
            ok, _msg = workspace.undo_file("sub/config")
        self.assertFalse(ok)
        self.assertNotIn("from_undo", self._git_config_text())


if __name__ == "__main__":
    unittest.main()
