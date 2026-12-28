"""Editing and undo should preserve a file's original line endings."""
import os
import tempfile
import unittest
from unittest.mock import patch

from studio.codex import workspace


class CRLFEditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.realpath(self.tmp.name)
        self.root_patch = patch.object(workspace, "code_workspace_root", return_value=self.root)
        self.root_patch.start()
        self.addCleanup(self.root_patch.stop)
        workspace.undo_clear()
        self.addCleanup(workspace.undo_clear)
        self.path = os.path.join(self.root, "file.txt")
        self.original = b"first\r\nsecond\r\nthird\r\n"
        with open(self.path, "wb") as f:
            f.write(self.original)

    def check_edit_and_undo(self, edit):
        edit()
        with open(self.path, "rb") as f:
            self.assertEqual(f.read(), b"first\r\nSECOND\r\nthird\r\n")
        self.assertTrue(workspace.undo_file("file.txt")[0])
        with open(self.path, "rb") as f:
            self.assertEqual(f.read(), self.original)

    def test_single_edit_and_undo(self):
        self.check_edit_and_undo(lambda: workspace.ws_edit_file("file.txt", "second", "SECOND"))

    def test_batch_edit_and_undo(self):
        self.check_edit_and_undo(lambda: workspace.ws_edit_file_batch(
            "file.txt", [{"old_text": "second", "new_text": "SECOND"}]))

    def test_append_and_undo_preserve_original_bytes(self):
        workspace.ws_write_file("file.txt", "extra\r\n", mode="append")
        with open(self.path, "rb") as f:
            self.assertEqual(f.read(), self.original + b"extra\r\n")
        self.assertTrue(workspace.undo_file("file.txt")[0])
        with open(self.path, "rb") as f:
            self.assertEqual(f.read(), self.original)

    def test_overwrite_undo_restores_original_bytes(self):
        workspace.ws_write_file("file.txt", "replacement\n")
        self.assertTrue(workspace.undo_file("file.txt")[0])
        with open(self.path, "rb") as f:
            self.assertEqual(f.read(), self.original)

    def test_mixed_line_endings_preserved_in_compute_edit_and_batch(self):
        """Issue #273: en enstaka CRLF-rad får inte konvertera resten av filen till CRLF."""
        mixed = "line1\nline2\nWIN = 'x'\r\nline4\nline5\n"
        expected = "line1\nline2\nWIN = 'x'\r\nline4\nLINE5\n"
        self.assertEqual(workspace.compute_edit(mixed, "line5", "LINE5", "m.py"), expected)
        got_batch, count = workspace.compute_batch(mixed, [{"old_text": "line5", "new_text": "LINE5"}])
        self.assertEqual(count, 1)
        self.assertEqual(got_batch, expected)
        # Redigering som träffar CRLF-raden ska bevara dess CRLF utan att röra övriga LF-rader
        expected_win = "line1\nline2\nWIN = 'y'\r\nline4\nline5\n"
        self.assertEqual(workspace.compute_edit(mixed, "WIN = 'x'\nline4", "WIN = 'y'\nline4", "m.py"), expected_win)
        got_batch2, _ = workspace.compute_batch(mixed, [{"old_text": "WIN = 'x'\nline4", "new_text": "WIN = 'y'\nline4"}])
        self.assertEqual(got_batch2, expected_win)
