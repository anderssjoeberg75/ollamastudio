"""Skyddade filer (inställnings-DB och tokenfil) får inte läsas via /api/github/file
eller via hårdlänk/skiftläge (Issue #219)."""
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import studio.config as config
from studio.codex import safefs, workspace
from tests.test_non_string_json import call


class GithubFileProtectedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ws = os.path.realpath(os.path.join(self.tmp.name, "ws"))
        os.makedirs(self.ws, exist_ok=True)
        self.orig_db = config.DB_PATH
        self.db_path = os.path.join(self.ws, "studio.db")
        config.DB_PATH = self.db_path
        self.addCleanup(self._restore_db)

        con = sqlite3.connect(self.db_path)
        con.execute("CREATE TABLE t (k TEXT, v TEXT)")
        con.execute("INSERT INTO t VALUES ('github_token', 'ghp_SECRET_VALUE')")
        con.commit()
        con.close()
        with open(self.db_path + "-wal", "w", encoding="utf-8") as f:
            f.write("ghp_SECRET_WAL")
        with open(os.path.join(self.ws, ".ollama_studio_token"), "w", encoding="utf-8") as f:
            f.write("tok_SECRET_TOKEN")
        with open(os.path.join(self.ws, "readme.txt"), "w", encoding="utf-8") as f:
            f.write("hello world\n")

    def _restore_db(self):
        config.DB_PATH = self.orig_db

    def test_github_file_refuses_settings_db_wal_and_token(self):
        """GET /api/github/file får inte läcka DB, WAL eller .ollama_studio_token."""
        for fname, secret in (
            ("studio.db", "ghp_SECRET_VALUE"),
            ("studio.db-wal", "ghp_SECRET_WAL"),
            (".ollama_studio_token", "tok_SECRET_TOKEN"),
        ):
            with self.subTest(fname=fname):
                with patch("studio.web.server.code_toggle_on", return_value=True), \
                     patch("studio.web.server.code_workspace_root", return_value=self.ws):
                    resp = call("GET", "/api/github/file?repo=&path=" + fname)
                self.assertTrue(resp.called)
                status = resp.call_args.args[1] if len(resp.call_args.args) > 1 else 200
                self.assertGreaterEqual(status, 400, f"{fname} should be blocked")
                self.assertNotIn(secret, str(resp.call_args.args[0]))

    def test_github_tree_hides_protected_files(self):
        """GET /api/github/tree ska inte lista databasen eller tokenfilen."""
        with patch("studio.web.server.code_toggle_on", return_value=True), \
             patch("studio.web.server.code_workspace_root", return_value=self.ws):
            resp = call("GET", "/api/github/tree?repo=")
        files = resp.call_args.args[0].get("files", [])
        self.assertIn("readme.txt", files)
        self.assertNotIn("studio.db", files)
        self.assertNotIn("studio.db-wal", files)
        self.assertNotIn(".ollama_studio_token", files)

    def test_hardlink_to_db_is_protected(self):
        """En hårdlänk till inställningsdatabasen ska vägras av ws_resolve, is_safe_regular_file och ws_list_dir."""
        alias = os.path.join(self.ws, "alias.db")
        os.link(self.db_path, alias)
        with patch.object(workspace, "code_workspace_root", return_value=self.ws):
            with self.assertRaises(ValueError):
                workspace.ws_resolve("alias.db")
            self.assertFalse(safefs.is_safe_regular_file(self.ws, alias))
            self.assertTrue(safefs.is_protected(alias))
            listing = workspace.ws_list_dir(".")
            self.assertFalse(any("alias.db" in f for f in listing["files"]))


if __name__ == "__main__":
    unittest.main()
