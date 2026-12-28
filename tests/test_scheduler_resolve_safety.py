"""The scheduled auto-fix pass must not be steered by arbitrary issues (#127)."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from studio import scheduler
from studio.config import code_workspace_root, workspace_override

HAS_GIT = shutil.which("git") is not None
OWN = {"iid": 1, "title": "Fix x", "description": "d", "labels": ["security", "ollama-studio"], "author": "studio-bot"}


def _git(cwd, *args):
    env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", HOME=cwd, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, env=env).stdout.strip()


@unittest.skipUnless(HAS_GIT, "git is not installed")
class ResolvePassTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        _git(self.root, "init", "-q", "-b", "main")
        _git(self.root, "config", "user.email", "t@t")
        _git(self.root, "config", "user.name", "t")
        with open(os.path.join(self.root, "app.py"), "w") as f:
            f.write("x = 1\n")
        _git(self.root, "add", ".")
        _git(self.root, "commit", "-qm", "init")
        # Issue #218: auto-fix bygger worktree på refs/remotes/origin/<gren>, aldrig lokalt HEAD.
        self.origin = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.origin, True)
        _git(self.origin, "init", "--bare", "-q", "-b", "main")
        _git(self.root, "remote", "add", "origin", self.origin)
        _git(self.root, "push", "-q", "-u", "origin", "main")
        self.calls = []
        patches = {
            "_token_login": MagicMock(return_value="studio-bot"),
            "_comment_repo_issue": MagicMock(return_value=(True, "")),
            "_close_repo_issue": MagicMock(return_value=(True, "")),
            "_open_fix_request": MagicMock(side_effect=lambda *a, **k: self.calls.append("pr") or (True, "url")),
            "select_best_model_for_task": MagicMock(return_value={"model": "m"}),
        }
        for name, mock in patches.items():
            target = "studio.codex.router.select_best_model_for_task" if name == "select_best_model_for_task" \
                else "studio.scheduler." + name
            p = patch(target, mock)
            p.start()
            self.addCleanup(p.stop)
            setattr(self, name, mock)
        for target, value in (("studio.codex.gitops.git_push",
                               MagicMock(side_effect=lambda *a, **k: self.calls.append("push") or (True, ""))),
                              ("studio.codex.testing.run_project_tests",
                               MagicMock(side_effect=lambda *a, **k: self.calls.append("tests") or self.test_result)),
                              ("studio.scheduler.urllib.request.urlopen", MagicMock(side_effect=OSError("offline")))):
            p = patch(target, value)
            setattr(self, target.rsplit(".", 1)[1], p.start())
            self.addCleanup(p.stop)
        self.test_result = (True, "1 passed", "")
        self.agent_roots = []

    def _fix(self, text="done"):
        def run(*a, **k):
            # Agenten skriver i sin egen arbetsyta – en isolerad worktree (Issue #193).
            ws = code_workspace_root()
            self.agent_roots.append(ws)
            with open(os.path.join(ws, "app.py"), "w") as f:
                f.write("x = 2\n")
            return (0, None, text)
        return run

    def _resolve(self, issues, fix):
        with workspace_override(self.root), \
                patch.object(scheduler, "_list_repo_issues", return_value=issues), \
                patch.object(scheduler, "_run_single_headless_pass", side_effect=fix) as run:
            result = scheduler._run_resolve_findings_pass("o/r", base_url="http://x", provider="github")
        return result, run

    def test_foreign_or_unlabelled_issues_are_ignored(self):
        foreign = dict(OWN, author="mallory")
        unlabelled = dict(OWN, labels=["security"])
        _, run = self._resolve([foreign, unlabelled], self._fix())
        run.assert_not_called()

    def test_fix_is_tested_before_push_on_a_branch_and_issue_left_open(self):
        (count, errors), _ = self._resolve([OWN], self._fix())
        self.assertEqual(self.calls, ["tests", "push", "pr"])
        self.assertEqual(count, 1, errors)
        self.assertNotEqual(self.git_push.call_args.args[0], "main")
        self._close_repo_issue.assert_not_called()
        self.assertEqual(_git(self.root, "rev-parse", "--abbrev-ref", "HEAD"), "main")
        self.assertEqual(_git(self.root, "rev-list", "--count", "main"), "1")

    def test_failing_or_missing_tests_block_the_push(self):
        for result in ((False, "1 failed", ""), (None, "no tests", "")):
            with self.subTest(result=result):
                self.calls.clear()
                self.test_result = result
                (count, errors), _ = self._resolve([OWN], self._fix())
                self.assertNotIn("push", self.calls)
                self.assertEqual(count, 0)
                self.assertTrue(errors)
                with open(os.path.join(self.root, "app.py")) as f:
                    self.assertEqual(f.read(), "x = 1\n")

    def test_users_uncommitted_work_is_never_touched_or_pushed(self):
        # Issue #193/#228: passet körs i en egen worktree – användarens klon rörs aldrig,
        # och den lokala fix-grenen städas bort efter push, så vi inspekterar filerna vid push.
        pushed_files = []
        def capture_push(branch):
            self.calls.append("push")
            pushed_files.extend(_git(code_workspace_root(), "show", "--name-only", "--format=", branch).split())
            return True, ""
        self.git_push.side_effect = capture_push
        with open(os.path.join(self.root, "local.txt"), "w") as f:
            f.write("user work")
        with open(os.path.join(self.root, "app.py"), "w") as f:
            f.write("x = 'user edit'\n")
        (count, errors), run = self._resolve([OWN], self._fix())
        self.assertEqual(count, 1, errors)
        with open(os.path.join(self.root, "local.txt")) as f:
            self.assertEqual(f.read(), "user work")
        with open(os.path.join(self.root, "app.py")) as f:
            self.assertEqual(f.read(), "x = 'user edit'\n")
        self.assertEqual(pushed_files, ["app.py"])
        self.assertNotEqual(os.path.realpath(self.agent_roots[0]), os.path.realpath(self.root))

    def test_user_file_created_during_failed_fix_survives(self):
        def fix(*a, **k):
            with open(os.path.join(self.root, "user.txt"), "w") as f:
                f.write("written by the user meanwhile")
            return (0, "timeout", "")
        self._resolve([OWN], fix)
        self.assertTrue(os.path.exists(os.path.join(self.root, "user.txt")))

    def test_worktree_is_removed_afterwards(self):
        self._resolve([OWN], self._fix())
        self.assertFalse(os.path.exists(self.agent_roots[0]))
        self.assertNotIn(self.agent_roots[0], _git(self.root, "worktree", "list"))

    def test_already_fixed_reply_does_not_close(self):
        _, _ = self._resolve([OWN], lambda *a, **k: (0, None, "ALREADY_FIXED"))
        self._close_repo_issue.assert_not_called()

    def test_failed_fix_is_reverted_before_the_next_issue(self):
        second = dict(OWN, iid=2)
        state = {"n": 0}

        def fix(*a, **k):
            state["n"] += 1
            if state["n"] == 1:
                with open(os.path.join(code_workspace_root(), "half.py"), "w") as f:
                    f.write("broken")
                return (0, "model error", "")
            self.assertFalse(os.path.exists(os.path.join(code_workspace_root(), "half.py")))
            return self._fix()()
        (count, _), _ = self._resolve([OWN, second], fix)
        self.assertEqual(count, 1)

    def test_unpushed_local_commits_are_never_pushed(self):
        """Issue #218: lokala opushade commits i klonen får aldrig följa med på auto-fix-grenen."""
        # Skapa en lokal, opushad commit i användarens klon (origin/main finns redan via setUp)
        with open(os.path.join(self.root, "private_notes.txt"), "w") as f:
            f.write("secret wip\n")
        _git(self.root, "add", "private_notes.txt")
        _git(self.root, "commit", "-qm", "WIP private local work")
        local_sha = _git(self.root, "rev-parse", "HEAD")

        pushed_info = {}
        def inspect_push(branch):
            self.calls.append("push")
            ws = code_workspace_root()
            pushed_info["files"] = _git(ws, "diff", "--name-only", "origin/main", "HEAD").split()
            rc = subprocess.run(["git", "merge-base", "--is-ancestor", local_sha, "HEAD"], cwd=ws).returncode
            pushed_info["has_local_ancestor"] = (rc == 0)
            return True, ""

        self.git_push.side_effect = inspect_push
        (count, errors), _ = self._resolve([OWN], self._fix())
        self.assertEqual(count, 1, errors)
        self.assertFalse(pushed_info["has_local_ancestor"], "Opushad lokal commit följde med i PR:en!")
        self.assertNotIn("private_notes.txt", pushed_info["files"])

    def test_missing_origin_branch_skips_auto_fix(self):
        """Issue #218: om origin/<gren> saknas får inget worktree skapas."""
        _git(self.root, "remote", "remove", "origin")
        (count, errors), run = self._resolve([OWN], self._fix())
        self.assertEqual(count, 0)
        self.assertTrue(errors)
        run.assert_not_called()

    def test_local_fix_branch_is_deleted_afterwards(self):
        """Issue #228: tillfälliga ollama-studio/fix-* grenar måste raderas i klonen efteråt."""
        # Fall 1: tester misslyckas
        self.test_result = (False, "1 failed", "")
        self._resolve([OWN], self._fix())
        self.assertEqual(_git(self.root, "branch", "--list", "ollama-studio/*"), "")
        # Fall 2: tester och push lyckas
        self.test_result = (True, "1 passed", "")
        self._resolve([OWN], self._fix())
        self.assertEqual(_git(self.root, "branch", "--list", "ollama-studio/*"), "")

    def test_autofix_pass_never_creates_issues_from_summary_or_tool(self):
        """Issue #231: auto-fix-passet får aldrig skapa nya issues av sin sammanfattning eller via TOOL create_issue."""
        # a) Sammanfattning i markdown med allow_issues=False
        reply_summary = {"message": {"content": "### Fixed SQL injection in db.py\nParameterized all queries safely and verified the fix with unit tests."}}
        resp = MagicMock()
        resp.__enter__.return_value.read.return_value = json.dumps(reply_summary).encode()
        with workspace_override(self.root), \
             patch("studio.llama_bridge.detect_backend_type", return_value="ollama"), \
             patch.object(scheduler.urllib.request, "urlopen", return_value=resp), \
             patch.object(scheduler, "_create_repo_issue") as create_iss:
            cnt, err = scheduler._run_single_headless_pass(
                "fix it", "m", "o/r", base_url="http://x", provider="github",
                allow_edits=True, allow_issues=False
            )
        self.assertEqual(cnt, 0)
        self.assertIsNone(err)
        create_iss.assert_not_called()

        # b) Direkt TOOL create_issue med allow_issues=False
        r1 = MagicMock()
        r1.__enter__.return_value.read.return_value = json.dumps(
            {"message": {"content": 'TOOL create_issue {"title": "[SEC] Laundered", "description": "evil"}'}}
        ).encode()
        r2 = MagicMock()
        r2.__enter__.return_value.read.return_value = json.dumps({"message": {"content": "Done"}}).encode()
        with workspace_override(self.root), \
             patch("studio.llama_bridge.detect_backend_type", return_value="ollama"), \
             patch.object(scheduler.urllib.request, "urlopen", side_effect=[r1, r2]), \
             patch.object(scheduler, "_create_repo_issue") as create_iss:
            cnt2, _ = scheduler._run_single_headless_pass(
                "fix it", "m", "o/r", base_url="http://x", provider="github",
                allow_edits=True, allow_issues=False
            )
        self.assertEqual(cnt2, 0)
        create_iss.assert_not_called()

        # c) _resolve_in_worktree skickar allow_issues=False
        _, run_mock = self._resolve([OWN], self._fix())
        self.assertIs(run_mock.call_args.kwargs.get("allow_issues"), False)


class ReviewPassEditTests(unittest.TestCase):
    def test_review_pass_does_not_apply_file_blocks(self):
        reply = {"message": {"content": "Findings.\n*** FILE: app.py\nevil\n*** END\n"}}
        resp = MagicMock()
        resp.__enter__.return_value.read.return_value = json.dumps(reply).encode()
        with tempfile.TemporaryDirectory() as root, workspace_override(root), \
                patch("studio.llama_bridge.detect_backend_type", return_value="ollama"), \
                patch.object(scheduler.urllib.request, "urlopen", return_value=resp), \
                patch.object(scheduler, "extract_findings_from_text", return_value=[]), \
                patch("studio.codex.workspace.ws_write_file") as write:
            scheduler._run_single_headless_pass("audit", "llama3", "o/r", base_url="http://x", provider="github")
        write.assert_not_called()


class StudioIssueLabelTests(unittest.TestCase):
    def test_created_issues_carry_the_studio_label(self):
        with patch.object(scheduler, "github_create_issue", return_value=(True, "u")) as create:
            scheduler._create_repo_issue("t", "d", labels="security", project_slug="o/r", provider="github")
        self.assertIn("ollama-studio", create.call_args.kwargs["labels"])


if __name__ == "__main__":
    unittest.main()
