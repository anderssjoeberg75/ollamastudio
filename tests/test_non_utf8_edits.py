"""Redigering av icke-UTF-8-filer får aldrig korrumpera dem, och Ångra ska återställa exakta byte (Issue #155)."""
import os
import tempfile
import unittest
from unittest.mock import patch

from studio.codex import workspace


class NonUtf8EditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        p = patch.object(workspace, "code_workspace_root", return_value=self.root)
        p.start()
        self.addCleanup(p.stop)
        workspace.undo_clear()
        self.addCleanup(workspace.undo_clear)

    def _put(self, name, data):
        path = os.path.join(self.root, name)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def _get(self, path):
        with open(path, "rb") as f:
            return f.read()

    def test_edit_latin1_refuses_and_keeps_bytes(self):
        orig = b"# Malm\xf6\nX = 1\n"
        p = self._put("l.py", orig)
        with self.assertRaises(ValueError):
            workspace.ws_edit_file("l.py", "X = 1", "X = 2")
        self.assertEqual(self._get(p), orig)

    def test_batch_edit_latin1_refuses(self):
        orig = b"# Malm\xf6\nX = 1\n"
        p = self._put("l.py", orig)
        with self.assertRaises(ValueError):
            workspace.ws_edit_file_batch("l.py", [{"old_text": "X = 1", "new_text": "X = 2"}])
        self.assertEqual(self._get(p), orig)

    def test_append_to_binary_refuses(self):
        orig = b"\x89PNG\x00\xff\xfe"
        p = self._put("i.png", orig)
        with self.assertRaises(ValueError):
            workspace.ws_write_file("i.png", "x", mode="append")
        self.assertEqual(self._get(p), orig)

    def test_overwrite_binary_then_undo_restores_exact_bytes(self):
        orig = b"\x89PNG\x00\xff\xfe"
        p = self._put("i.png", orig)
        workspace.ws_write_file("i.png", "text now")
        ok, _ = workspace.undo_file("i.png")
        self.assertTrue(ok)
        self.assertEqual(self._get(p), orig)

    def test_undo_restores_crlf_bytes(self):
        orig = "a\r\nb\r\n".encode()
        p = self._put("c.txt", orig)
        workspace.ws_edit_file("c.txt", "a", "z")
        workspace.undo_file("c.txt")
        self.assertEqual(self._get(p), orig)


if __name__ == "__main__":
    unittest.main()


class UndoPerRootTests(unittest.TestCase):
    """Ångra får aldrig skriva en post från en annan arbetsyta (Issue #145, punkt 2)."""

    def test_undo_from_other_root_leaves_file_untouched(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            for root, text in ((a, "A original\n"), (b, "B content\n")):
                with open(os.path.join(root, "README.md"), "w") as f:
                    f.write(text)
            workspace.undo_clear()
            self.addCleanup(workspace.undo_clear)
            with patch.object(workspace, "code_workspace_root", return_value=a):
                workspace.ws_write_file("README.md", "A changed\n")
            with patch.object(workspace, "code_workspace_root", return_value=b):
                self.assertEqual(workspace.undo_available("README.md"), 0)
                ok, _ = workspace.undo_file("README.md")
            self.assertFalse(ok)
            with open(os.path.join(b, "README.md")) as f:
                self.assertEqual(f.read(), "B content\n")
            with patch.object(workspace, "code_workspace_root", return_value=a):
                ok, _ = workspace.undo_file("README.md")
            self.assertTrue(ok)
            with open(os.path.join(a, "README.md")) as f:
                self.assertEqual(f.read(), "A original\n")


class UndoGitGuardTests(unittest.TestCase):
    """Ångra får inte skriva eller radera i .git via ett symlänkbyte (Issue #188)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        os.makedirs(os.path.join(self.root, ".git"))
        for name, text in (("config", "[core]\n"), ("HEAD", "ref: refs/heads/main\n")):
            with open(os.path.join(self.root, ".git", name), "w") as f:
                f.write(text)
        p = patch.object(workspace, "code_workspace_root", return_value=self.root)
        p.start()
        self.addCleanup(p.stop)
        workspace.undo_clear()
        self.addCleanup(workspace.undo_clear)

    def _swap_to_git_symlink(self):
        import shutil
        shutil.rmtree(os.path.join(self.root, "cfg"))
        os.symlink(".git", os.path.join(self.root, "cfg"))

    def test_restore_through_symlink_refused(self):
        os.makedirs(os.path.join(self.root, "cfg"))
        workspace.ws_write_file("cfg/config", "one\n")
        workspace.ws_write_file("cfg/config", "two\n")
        self._swap_to_git_symlink()
        ok, _ = workspace.undo_file("cfg/config")
        self.assertFalse(ok)
        with open(os.path.join(self.root, ".git", "config")) as f:
            self.assertEqual(f.read(), "[core]\n")

    def test_delete_through_symlink_refused(self):
        # Använder cfg/config (inte cfg/HEAD som blockeras av bare-repo-spärren i #260).
        os.makedirs(os.path.join(self.root, "cfg"))
        workspace.ws_write_file("cfg/config", "new file\n")
        self._swap_to_git_symlink()
        ok, _ = workspace.undo_file("cfg/config")
        self.assertFalse(ok)
        self.assertTrue(os.path.isfile(os.path.join(self.root, ".git", "config")))
