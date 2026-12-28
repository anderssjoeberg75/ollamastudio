"""Schemalagd sårbarhetsskanning och kodgenomgång av alla eller valda repon."""
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import studio.config as config
from studio import scheduler


class MultiRepoScheduleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.orig = config.DB_PATH
        config.DB_PATH = os.path.join(self.tmp.name, "s.db")
        self.addCleanup(setattr, config, "DB_PATH", self.orig)

    def test_save_and_read_scope_targets_and_harness(self):
        job = scheduler.schedule_save({"project": "", "scope": "selected", "provider": "github",
                                       "targets": ["me/a", "me/b", "bad name", "me/a"],
                                       "run_harness": True, "harness_profile": "deep",
                                       "harness_issues": True, "run_security": False,
                                       "run_ponytail": True})
        self.assertEqual(job["scope"], "selected")
        self.assertEqual(job["targets"], ["me/a", "me/b"])
        self.assertTrue(job["run_harness"])
        self.assertEqual(job["harness_profile"], "deep")
        self.assertTrue(job["harness_issues"])
        self.assertTrue(job["project"])                    # visningsnamn för listan

    def test_all_scope_needs_no_project_and_defaults(self):
        job = scheduler.schedule_save({"scope": "all", "provider": "github"})
        self.assertEqual(job["scope"], "all")
        self.assertFalse(job["run_harness"])
        self.assertEqual(job["harness_profile"], "standard")
        self.assertFalse(job["harness_issues"])

    def test_invalid_values_rejected(self):
        with self.assertRaises(ValueError):
            scheduler.schedule_save({"scope": "everything", "project": "a/b"})
        with self.assertRaises(ValueError):
            scheduler.schedule_save({"scope": "selected", "targets": []})
        with self.assertRaises(ValueError):
            scheduler.schedule_save({"scope": "single", "project": ""})
        job = scheduler.schedule_save({"project": "a/b", "harness_profile": "nuke"})
        self.assertEqual(job["harness_profile"], "standard")

    def test_old_single_project_jobs_still_work(self):
        job = scheduler.schedule_save({"project": "me/one", "provider": "github"})
        self.assertEqual(job["scope"], "single")
        self.assertEqual(scheduler.schedule_targets(job), [("me/one", "github")])

    def test_all_scope_expands_to_every_repo_at_run_time(self):
        job = scheduler.schedule_save({"scope": "all", "provider": "github"})
        repos = [{"slug": "me/private-one", "private": True}, {"slug": "org/two", "private": False}]
        with patch("studio.codex.github.github_list_repos", return_value=(repos, None)) as gl, \
             patch("studio.config.setting_str", side_effect=lambda k: "tok" if k == "github_token" else ""):
            self.assertEqual(scheduler.schedule_targets(job),
                             [("me/private-one", "github"), ("org/two", "github")])
        self.assertTrue(gl.call_args.kwargs.get("force"))

    def test_all_scope_without_provider_includes_gitlab(self):
        job = scheduler.schedule_save({"scope": "all"})
        with patch("studio.codex.github.github_list_repos", return_value=([{"slug": "me/a"}], None)), \
             patch("studio.codex.gitlab.gitlab_list_repos", return_value=([{"slug": "g/s/p"}], None)), \
             patch("studio.config.setting_str", return_value="tok"):
            self.assertEqual(scheduler.schedule_targets(job), [("me/a", "github"), ("g/s/p", "gitlab")])

    def test_execute_runs_review_and_harness_for_each_repo(self):
        job = scheduler.schedule_save({"scope": "selected", "provider": "github",
                                       "targets": ["me/a", "me/b"], "run_harness": True,
                                       "run_security": True, "run_ponytail": True, "run_test": False})
        calls = []
        with patch.object(scheduler, "run_headless_audit",
                          side_effect=lambda **kw: calls.append(("audit", kw["project"])) or (True, "ok", 1, 0)), \
             patch.object(scheduler, "_run_harness_scan",
                          side_effect=lambda slug, provider, profile, issues, status_cb=None:
                          calls.append(("harness", slug)) or (True, 2)):
            scheduler._execute_job(job["id"])
        self.assertEqual(calls, [("audit", "me/a"), ("harness", "me/a"), ("audit", "me/b"), ("harness", "me/b")])
        status = scheduler.schedule_get(job["id"])["last_status"]
        self.assertIn("2/2", status)
        self.assertIn("4", status)                       # 2 + 2 bekräftade harness-fynd

    def test_one_failing_repo_does_not_stop_the_rest(self):
        job = scheduler.schedule_save({"scope": "selected", "provider": "github",
                                       "targets": ["me/a", "me/b"], "run_ponytail": True,
                                       "run_security": False, "run_test": False})
        seen = []

        def audit(**kw):
            seen.append(kw["project"])
            if kw["project"] == "me/a":
                raise RuntimeError("clone failed")
            return True, "ok", 0, 1
        with patch.object(scheduler, "run_headless_audit", side_effect=audit):
            scheduler._execute_job(job["id"])
        self.assertEqual(seen, ["me/a", "me/b"])
        self.assertIn("1/2", scheduler.schedule_get(job["id"])["last_status"])

    def test_harness_only_schedule_skips_llm_review(self):
        job = scheduler.schedule_save({"project": "me/a", "provider": "github", "run_harness": True,
                                       "run_security": False, "run_ponytail": False, "run_test": False})
        with patch.object(scheduler, "run_headless_audit") as audit, \
             patch.object(scheduler, "_run_harness_scan", return_value=(True, 0)) as h:
            scheduler._execute_job(job["id"])
        audit.assert_not_called()
        h.assert_called_once()

    def test_harness_scan_waits_for_the_run(self):
        runner = MagicMock()
        runner.status = "completed"
        runner.confirmed = [{"id": 1}, {"id": 2}, {"id": 3}]
        with patch("studio.harness.engine.start_vulnerability_harness", return_value=("vh-1", runner)) as start:
            ok, n = scheduler._run_harness_scan("me/a", "github", "quick", False)
        self.assertTrue(ok)
        self.assertEqual(n, 3)
        runner.join.assert_called()
        kw = start.call_args.kwargs
        self.assertEqual((kw["project"], kw["provider"], kw["profile"], kw["create_issues"]),
                         ("me/a", "github", "quick", False))
        self.assertTrue(kw["return_runner"])

    def test_two_schedules_never_audit_the_same_repo_concurrently(self):
        """Issue #228: två scheman som täcker samma repo måste serialiseras per repo."""
        import threading, time
        j1 = scheduler.schedule_save({"project": "me/shared", "provider": "github",
                                      "run_security": True, "run_ponytail": False})
        j2 = scheduler.schedule_save({"scope": "selected", "provider": "github",
                                      "targets": ["me/shared"], "run_security": True,
                                      "run_ponytail": False})
        lock = threading.Lock()
        active, peak = {}, {"max": 0}

        def slow_audit(**kw):
            slug = kw["project"]
            with lock:
                active[slug] = active.get(slug, 0) + 1
                peak["max"] = max(peak["max"], active[slug])
            time.sleep(0.15)
            with lock:
                active[slug] -= 1
            return True, "ok", 0, 0

        with patch.object(scheduler, "run_headless_audit", side_effect=slow_audit):
            t1 = threading.Thread(target=scheduler._execute_job, args=(j1["id"],))
            t2 = threading.Thread(target=scheduler._execute_job, args=(j2["id"],))
            t1.start(); t2.start()
            t1.join(timeout=10); t2.join(timeout=10)
        self.assertEqual(peak["max"], 1, "Samma repo granskades parallellt av två scheman!")

    def test_harness_only_schedule_does_not_run_review_even_without_run_test_key(self):
        """Issue #265: schema med bara harness (utan run_test-fält från UI) får inte köra run_headless_audit."""
        job = scheduler.schedule_save({
            "project": "me/a", "provider": "github", "branch": "develop",
            "run_harness": True, "run_security": False, "run_ponytail": False, "run_resolve": False,
        })
        with patch.object(scheduler, "run_headless_audit") as audit, \
             patch.object(scheduler, "_run_harness_scan", return_value=(True, 2)) as h:
            scheduler._execute_job(job["id"])
        audit.assert_not_called()
        h.assert_called_once()
        self.assertEqual(h.call_args.kwargs.get("branch"), "develop")
        status = scheduler.schedule_get(job["id"])["last_status"]
        self.assertFalse(status.startswith("Fel"), f"Oväntad felstatus: {status}")

    def test_multi_repo_failure_status_includes_swedish_error_reason(self):
        """Issue #266: svensk feltext från run_headless_audit ska synas i flerrepostatusen."""
        job = scheduler.schedule_save({"scope": "selected", "provider": "github",
                                       "targets": ["me/ok", "me/bad"],
                                       "run_security": True, "run_ponytail": False})
        def audit(**kw):
            if kw["project"] == "me/bad":
                return False, "Kunde inte hämta repot: nätverksfel", 0, 0
            return True, "Klar", 0, 0
        with patch.object(scheduler, "run_headless_audit", side_effect=audit):
            scheduler._execute_job(job["id"])
        status = scheduler.schedule_get(job["id"])["last_status"]
        self.assertIn("1/2", status)
        self.assertIn("me/bad", status)
        self.assertIn("Kunde inte hämta repot", status)


if __name__ == "__main__":
    unittest.main()
