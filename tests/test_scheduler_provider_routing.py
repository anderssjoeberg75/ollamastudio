"""A scheduled job must never route an ambiguous repo to another provider."""
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from studio import config, scheduler


class ProviderRoutingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.original_db = config.DB_PATH
        config.DB_PATH = os.path.join(self.tmp.name, "settings.db")
        self.addCleanup(setattr, config, "DB_PATH", self.original_db)
        config.db_init()
        config.settings_set({"github_token": "gh-test", "gitlab_token": "gl-test"})

    def test_explicit_gitlab_routes_issue_to_gitlab(self):
        with patch.object(scheduler, "github_create_issue") as github, \
                patch.object(scheduler, "gitlab_create_issue", return_value=(True, "ok")) as gitlab:
            self.assertEqual(scheduler._create_repo_issue("title", project_slug="group/proj", provider="gitlab"),
                             (True, "ok"))
        github.assert_not_called()
        gitlab.assert_called_once()

    def test_ambiguous_slug_does_not_contact_a_provider(self):
        with patch.object(scheduler, "github_create_issue") as github, \
                patch.object(scheduler, "gitlab_create_issue") as gitlab:
            with self.assertRaisesRegex(ValueError, "provider"):
                scheduler._create_repo_issue("title", project_slug="group/proj")
        github.assert_not_called()
        gitlab.assert_not_called()

    def test_old_database_is_migrated_and_provider_round_trips(self):
        with sqlite3.connect(config.DB_PATH) as conn:
            conn.execute("CREATE TABLE schedules (id TEXT PRIMARY KEY, project TEXT NOT NULL, branch TEXT DEFAULT '', "
                         "run_security INTEGER DEFAULT 1, run_ponytail INTEGER DEFAULT 1, interval_hours INTEGER DEFAULT 24, "
                         "next_run REAL DEFAULT 0, last_run REAL DEFAULT 0, last_status TEXT DEFAULT '', enabled INTEGER DEFAULT 1)")
        scheduler.scheduler_db_init()
        with sqlite3.connect(config.DB_PATH) as conn:
            self.assertIn("provider", [row[1] for row in conn.execute("PRAGMA table_info(schedules)")])
        job = scheduler.schedule_save({"project": "group/proj", "provider": "gitlab"})
        self.assertEqual(scheduler.schedule_get(job["id"])["provider"], "gitlab")

    def test_ambiguous_audit_does_not_clone_or_select_backend(self):
        with patch.object(scheduler.backends, "select_optimal_backend") as backend, \
                patch.object(scheduler, "gitlab_fetch_repo") as gitlab, \
                patch("studio.codex.github.github_fetch_repo") as github:
            ok, message, _, _ = scheduler.run_headless_audit("group/proj")
        self.assertFalse(ok)
        self.assertIn("provider", message.lower())
        backend.assert_not_called()
        gitlab.assert_not_called()
        github.assert_not_called()

    def test_explicit_gitlab_audit_uses_gitlab_clone(self):
        with patch.object(scheduler.backends, "select_optimal_backend", return_value="http://test"), \
                patch.object(scheduler, "_get_best_model_for_task", return_value="test"), \
                patch.object(scheduler, "gitlab_fetch_repo", return_value=(False, "stop", "")) as gitlab, \
                patch("studio.codex.github.github_fetch_repo") as github:
            result = scheduler.run_headless_audit("group/proj", provider="gitlab")
        self.assertFalse(result[0])
        gitlab.assert_called_once()
        github.assert_not_called()

    def test_mismatched_or_unrecognized_url_is_rejected(self):
        for url, provider in (("https://evilgithub.com/group/proj", "github"),
                              ("https://github.com/group/proj", "gitlab")):
            with self.subTest(url=url), self.assertRaises(ValueError):
                scheduler._provider_for(url, provider)
