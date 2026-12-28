"""Schemalagd kodgranskning: flera agenter granskar var sin del av repot parallellt."""
import os
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from studio import scheduler
from studio.config import code_workspace_root, workspace_override


def _tree(root, spec):
    for rel, n in spec.items():
        os.makedirs(os.path.join(root, rel), exist_ok=True)
        for i in range(n):
            with open(os.path.join(root, rel, "f%d.py" % i), "w") as f:
                f.write("x = 1\n")


class PartitionTests(unittest.TestCase):
    def test_partitions_cover_the_repo_and_are_balanced(self):
        root = tempfile.mkdtemp()
        _tree(root, {"api": 6, "web": 5, "db": 4, "cli": 3, "docs": 1})
        with open(os.path.join(root, "setup.py"), "w") as f:
            f.write("")
        parts = scheduler._partition_repo(root, 3)
        self.assertEqual(len(parts), 3)
        flat = sorted(p for part in parts for p in part)
        self.assertEqual(flat, sorted(["api", "web", "db", "cli", "docs", "setup.py"]))

    def test_single_big_directory_is_split_one_level_down(self):
        root = tempfile.mkdtemp()
        _tree(root, {"src/a": 5, "src/b": 5, "src/c": 5})
        parts = scheduler._partition_repo(root, 3)
        self.assertEqual(sorted(p for part in parts for p in part), ["src/a", "src/b", "src/c"])
        self.assertEqual(len(parts), 3)

    def test_never_more_parts_than_entries_and_skips_vendor_dirs(self):
        root = tempfile.mkdtemp()
        _tree(root, {"app": 2, "node_modules/x": 50, ".git": 3})
        parts = scheduler._partition_repo(root, 4)
        self.assertEqual(parts, [["app"]])

    def test_dotfiles_and_ci_config_are_assigned_to_some_agent(self):
        """Issue #226: dolda konfigurationsfiler som .github, .gitlab-ci.yml och .env* ska granskas."""
        root = tempfile.mkdtemp()
        _tree(root, {"src": 2, ".git": 3, "node_modules/pkg": 5})
        os.makedirs(os.path.join(root, ".github", "workflows"), exist_ok=True)
        for rel in (".github/workflows/ci.yml", ".gitlab-ci.yml", ".env.production", ".htaccess"):
            with open(os.path.join(root, rel), "w", encoding="utf-8") as f:
                f.write("x\n")
        parts = scheduler._partition_repo(root, 4)
        flat = {p for part in parts for p in part}
        self.assertIn(".github", flat)
        self.assertIn(".gitlab-ci.yml", flat)
        self.assertIn(".env.production", flat)
        self.assertIn(".htaccess", flat)
        self.assertNotIn(".git", flat)
        self.assertNotIn("node_modules", flat)


class ReviewSquadTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        _tree(self.root, {"api": 3, "web": 3, "db": 3})
        self.created = []
        p = patch.object(scheduler, "_create_repo_issue",
                         side_effect=lambda t, d="", labels=None, project_slug=None, provider="":
                         self.created.append(t) or (True, "url"))
        p.start()
        self.addCleanup(p.stop)
        p2 = patch.object(scheduler, "_list_repo_issues", return_value=[{"title": "Already reported"}])
        p2.start()
        self.addCleanup(p2.stop)

    def test_agents_run_in_parallel_in_the_repo_with_their_own_scope(self):
        lock, state = threading.Lock(), {"now": 0, "peak": 0}
        seen = []

        def fake_pass(prompt, model, project, base_url=None, provider="", issue_sink=None, **kw):
            with lock:
                state["now"] += 1
                state["peak"] = max(state["peak"], state["now"])
                seen.append((code_workspace_root(), prompt))
            time.sleep(0.05)
            issue_sink.create("SQL injection in query builder", "d")
            with lock:
                state["now"] -= 1
            return 0, None
        with workspace_override(self.root), \
             patch.object(scheduler, "_run_single_headless_pass", side_effect=fake_pass), \
             patch.object(scheduler, "agent_parallelism", return_value=3):
            count, errors = scheduler._run_review_squad("AUDIT", "m", "o/r", base_url="http://x", provider="github")
        self.assertGreater(state["peak"], 1)
        self.assertEqual(len(seen), 3)
        self.assertTrue(all(os.path.realpath(ws) == os.path.realpath(self.root) for ws, _ in seen))
        scopes = [p.split("ASSIGNED SCOPE", 1)[1] for _, p in seen]
        self.assertEqual(len(set(scopes)), 3)
        self.assertEqual(self.created, ["SQL injection in query builder"])   # en issue, inte tre
        self.assertEqual(count, 1)
        self.assertEqual(errors, [])

    def test_existing_open_issue_is_not_duplicated(self):
        def fake_pass(prompt, model, project, base_url=None, provider="", issue_sink=None, **kw):
            issue_sink.create("already reported", "d")
            return 0, None
        with workspace_override(self.root), \
             patch.object(scheduler, "_run_single_headless_pass", side_effect=fake_pass), \
             patch.object(scheduler, "agent_parallelism", return_value=2):
            count, _ = scheduler._run_review_squad("AUDIT", "m", "o/r", provider="github")
        self.assertEqual(self.created, [])
        self.assertEqual(count, 0)

    def test_same_kind_of_finding_in_different_files_is_not_a_duplicate(self):
        """Issue #227: fynd i olika filer får inte kastas som dubbletter pga ≥0.9 titellikhet."""
        sink = scheduler._IssueSink("o/r", "github")
        ok1, _ = sink.create("[SEC-1] Missing input validation in api/users.py", "desc 1")
        ok2, _ = sink.create("[SEC-2] Missing input validation in api/items.py", "desc 2")
        self.assertTrue(ok1)
        self.assertTrue(ok2)
        self.assertEqual(len(self.created), 2)

    def test_identical_title_is_still_deduplicated(self):
        """Issue #227: identiska fynd i samma fil ska fortfarande dedupliceras."""
        sink = scheduler._IssueSink("o/r", "github")
        ok1, _ = sink.create("[SEC-1] SQL injection in api/users.py", "desc 1")
        ok2, _ = sink.create("[SEC-2] SQL injection in api/users.py", "desc 2")
        self.assertTrue(ok1)
        self.assertFalse(ok2)
        self.assertEqual(len(self.created), 1)

    def test_sink_refuses_to_create_when_listing_fails(self):
        """Issue #259: misslyckas issue-listningen får _IssueSink aldrig publicera nya issues."""
        with patch.object(scheduler, "_list_repo_issues", side_effect=RuntimeError("HTTP 403")):
            sink = scheduler._IssueSink("o/r", "github")
            ok, msg = sink.create("[SEC-1] SQL injection in db.py", "desc")
        self.assertFalse(ok)
        self.assertEqual(self.created, [])
        self.assertIn("failed", msg.lower())

    def test_sink_checks_closed_issues_too(self):
        """Issue #259: _IssueSink ska lista state='all' så stängda fynd inte skapas om."""
        calls = []
        with patch.object(scheduler, "_list_repo_issues",
                          side_effect=lambda **kw: calls.append(kw) or [
                              {"title": "[SEC-1] SQL injection in db.py", "state": "closed"}
                          ]):
            sink = scheduler._IssueSink("o/r", "github")
            ok, _ = sink.create("[SEC-1] SQL injection in db.py", "desc")
        self.assertFalse(ok)
        self.assertEqual(self.created, [])
        self.assertEqual(calls[0].get("state"), "all")
        self.assertTrue(calls[0].get("raise_on_error"))

    def test_agent_errors_are_collected(self):
        def fake_pass(prompt, model, project, base_url=None, provider="", issue_sink=None, **kw):
            return 0, "model timeout"
        with workspace_override(self.root), \
             patch.object(scheduler, "_run_single_headless_pass", side_effect=fake_pass), \
             patch.object(scheduler, "agent_parallelism", return_value=2):
            _, errors = scheduler._run_review_squad("AUDIT", "m", "o/r", provider="github")
        self.assertEqual(len(errors), 2)

    def test_headless_pass_routes_issues_through_the_sink(self):
        sink = scheduler._IssueSink("o/r", "github")
        reply = {"message": {"content": 'TOOL create_issue {"title": "Broken auth", "description": "x"}'}}
        done = {"message": {"content": "Done."}}
        import json
        from unittest.mock import MagicMock
        resps = []
        for body in (reply, done):
            r = MagicMock()
            r.__enter__.return_value.read.return_value = json.dumps(body).encode()
            resps.append(r)
        with tempfile.TemporaryDirectory() as ws, workspace_override(ws), \
             patch("studio.llama_bridge.detect_backend_type", return_value="ollama"), \
             patch.object(scheduler.urllib.request, "urlopen", side_effect=resps):
            scheduler._run_single_headless_pass("audit", "llama3", "o/r", base_url="http://x",
                                                provider="github", issue_sink=sink)
        self.assertEqual(self.created, ["Broken auth"])
        self.assertEqual(sink.count, 1)


if __name__ == "__main__":
    unittest.main()


class AgentParallelismSettingTests(unittest.TestCase):
    def test_value_is_clamped_and_defaults_to_four(self):
        import studio.config as config
        for raw, want in (("", 4), ("3", 3), ("0", 1), ("50", 8), ("many", 4)):
            with self.subTest(raw=raw), patch.object(config, "setting_str", return_value=raw):
                self.assertEqual(config.agent_parallelism(), want)
