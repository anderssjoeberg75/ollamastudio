"""Inställningsdatabasen och tokenfilen får aldrig nås via agentens/MCP:s filverktyg (Issue #192)."""
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import studio.config as config
from studio.codex import workspace


class ProtectedFilesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        self.orig = config.DB_PATH
        config.DB_PATH = os.path.join(self.root, "ollama_studio.db")
        self.addCleanup(setattr, config, "DB_PATH", self.orig)
        conn = sqlite3.connect(config.DB_PATH)
        conn.execute("CREATE TABLE s (k TEXT, v TEXT)")
        conn.execute("INSERT INTO s VALUES ('github_token', 'ghp_SUPERSECRET123')")
        conn.commit()
        conn.close()
        with open(os.path.join(self.root, ".ollama_studio_token"), "w") as f:
            f.write("tok_SUPERSECRET456")
        with open(os.path.join(self.root, "ok.py"), "w") as f:
            f.write("x = 1\n")
        p = patch.object(workspace, "code_workspace_root", return_value=self.root)
        p.start()
        self.addCleanup(p.stop)

    def test_read_and_write_refused(self):
        for name in ("ollama_studio.db", ".ollama_studio_token", "./ollama_studio.db", "ollama_studio.db-wal"):
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    workspace.ws_read_file(name)
                with self.assertRaises(ValueError):
                    workspace.ws_write_file(name, "x")

    def test_symlink_to_db_refused(self):
        os.symlink(config.DB_PATH, os.path.join(self.root, "innocent.txt"))
        with self.assertRaises(ValueError):
            workspace.ws_read_file("innocent.txt")

    def test_search_and_listing_skip_secrets(self):
        self.assertEqual(workspace.ws_search("SUPERSECRET")["hits"], [])
        files = [f.split(" (")[0] for f in workspace.ws_list_dir(".")["files"]]
        self.assertNotIn("ollama_studio.db", files)
        self.assertNotIn(".ollama_studio_token", files)
        self.assertIn("ok.py", files)

    def test_normal_file_still_readable(self):
        self.assertIn("x = 1", workspace.ws_read_file("ok.py")["content"])


if __name__ == "__main__":
    unittest.main()
