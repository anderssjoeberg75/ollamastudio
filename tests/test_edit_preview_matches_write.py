"""Förhandsvisningen av en redigering ska vara exakt det som skrivs (Issue #145, punkt 3)."""
import os
import tempfile
import unittest
from unittest.mock import patch

from studio.codex import workspace
from studio.codex.protocol import agent_tool_exec


class Ctx:
    def __init__(self):
        self.previews = []
        self.writes = []

    def ask(self, kind, key, title, detail="", danger=False):
        self.previews.append(detail)
        return True


class EditPreviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for target in ("studio.codex.workspace.code_workspace_root",):
            p = patch(target, return_value=self.tmp.name)
            p.start()
            self.addCleanup(p.stop)
        p = patch("studio.codex.protocol.code_enabled", return_value=True, create=True)
        p.start()
        self.addCleanup(p.stop)
        workspace.undo_clear()

    def test_fuzzy_match_preview_equals_written_diff(self):
        path = os.path.join(self.tmp.name, "a.py")
        with open(path, "w") as f:
            f.write("a = 0\n    x = 1\nb = 2\n")
        ctx = Ctx()
        out, ev = agent_tool_exec("edit_file", {"path": "a.py", "old_text": "  x = 1  ",
                                                "new_text": "  x = 2  "}, ctx)
        self.assertTrue(ev.get("wrote"), out)
        self.assertEqual(ctx.previews[0], ev["diff"])

    def test_compute_edit_is_pure_and_shared(self):
        updated = workspace.compute_edit("a\r\nb\r\n", "a", "z", "f")
        self.assertEqual(updated, "z\r\nb\r\n")
        with self.assertRaises(ValueError):
            workspace.compute_edit("a a", "a", "z", "f")


if __name__ == "__main__":
    unittest.main()


class BatchPreviewTests(EditPreviewTests):
    """Batch-förhandsvisningen i CRLF-filer visar bara den verkliga ändringen (Issue #201)."""

    def test_crlf_batch_preview_shows_one_change(self):
        path = os.path.join(self.tmp.name, "w.txt")
        with open(path, "wb") as f:
            f.write(b"a\r\nb\r\nc\r\nd\r\n")
        ctx = Ctx()
        out, ev = agent_tool_exec("edit_file", {"path": "w.txt", "edits": [{"old_text": "b", "new_text": "B"}]}, ctx)
        self.assertTrue(ev.get("wrote"), out)
        lines = ctx.previews[0].splitlines()
        self.assertEqual(len([l for l in lines if l.startswith("-") and not l.startswith("---")]), 1)
        self.assertEqual(len([l for l in lines if l.startswith("+") and not l.startswith("+++")]), 1)
        self.assertEqual(ctx.previews[0], ev["diff"])
        with open(path, "rb") as f:
            self.assertEqual(f.read(), b"a\r\nB\r\nc\r\nd\r\n")
