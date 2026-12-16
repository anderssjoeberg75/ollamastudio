"""Sårbarhetsskanningen ska kunna granska privata GitHub- och GitLab-repon."""
import io
import json
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from studio.harness.engine import VulnerabilityHarnessRunner
from studio.web.server import Handler


def _runner(project, provider="github"):
    return VulnerabilityHarnessRunner(run_id="p", project=project, use_skills=False, provider=provider)


class HarnessFetchTests(unittest.TestCase):
    def setUp(self):
        # Egen databas med harnessens tabeller – run() skriver sin sluttid där.
        import studio.config as config
        from studio.harness.engine import init_harness_db
        tmp = tempfile.mkdtemp()
        orig = config.DB_PATH
        config.DB_PATH = os.path.join(tmp, "h.db")
        self.addCleanup(setattr, config, "DB_PATH", orig)
        init_harness_db()

    def test_gitlab_project_is_cloned_from_gitlab(self):
        tmp = tempfile.mkdtemp()
        r = _runner("group/sub/private-proj", provider="gitlab")
        with patch("studio.codex.gitlab.gitlab_fetch_repo", return_value=(True, "ok", tmp)) as gl, \
             patch("studio.codex.github.github_fetch_repo") as gh:
            ok, msg, path = r._fetch_project()
        self.assertTrue(ok)
        self.assertEqual(path, tmp)
        gl.assert_called_once_with("group/sub/private-proj")
        gh.assert_not_called()

    def test_github_is_default(self):
        r = _runner("me/secret")
        with patch("studio.codex.github.github_fetch_repo", return_value=(True, "ok", "/x")) as gh:
            self.assertTrue(r._fetch_project()[0])
        gh.assert_called_once_with("me/secret")

    def test_private_access_failure_explains_token_scope(self):
        r = _runner("me/secret")
        with patch("studio.codex.github.github_fetch_repo",
                   return_value=(False, "Kloningen misslyckades: remote: Repository not found.", "")):
            ok, msg, _ = r._fetch_project()
        self.assertFalse(ok)
        self.assertIn("privat", msg.lower())

    def test_explicit_name_without_slash_is_refused_not_workspace(self):
        r = _runner("My Project")
        with patch.object(r, "_log") as log, patch.object(r, "_sync_db"), \
                patch("studio.config.code_workspace_root") as ws:
            r.run()
        ws.assert_not_called()
        self.assertEqual(r.status, "error")

    def test_workspace_path_project_is_still_allowed(self):
        r = _runner("/srv/my-workspace")
        with patch.object(r, "_log"), patch.object(r, "_sync_db"), \
                patch("studio.config.code_workspace_root", return_value=None) as ws:
            r.run()
        ws.assert_called()

    def test_unknown_provider_rejected(self):
        with self.assertRaises(ValueError):
            _runner("a/b", provider="bitbucket")


def _handler(method, path, body=None):
    raw = json.dumps(body or {}).encode()
    h = object.__new__(Handler)
    h.path = path
    h.headers = {"Content-Length": str(len(raw))}
    h.rfile = io.BytesIO(raw)
    h._host_ok = MagicMock(return_value=True)
    h._auth_ok = MagicMock(return_value=True)
    h._csrf_ok = MagicMock(return_value=True)
    h._send_json = MagicMock()
    return h


class HarnessRepoRouteTests(unittest.TestCase):
    def test_repo_list_works_with_codex_off_and_marks_private(self):
        h = _handler("GET", "/api/harness/repos")
        gh = [{"slug": "me/secret", "private": True}, {"slug": "me/open", "private": False}]
        gl = [{"slug": "grp/sub/p", "name": "P", "private": True}]
        with patch("studio.web.server.code_toggle_on", return_value=False), \
             patch("studio.web.server.github_list_repos", return_value=(gh, None)), \
             patch("studio.web.server.gitlab_list_repos", return_value=(gl, None)):
            h.do_GET()
        out = h._send_json.call_args.args[0]
        self.assertEqual([r["slug"] for r in out["github"]["repos"]], ["me/secret", "me/open"])
        self.assertTrue(out["github"]["repos"][0]["private"])
        self.assertEqual(out["gitlab"]["repos"][0]["slug"], "grp/sub/p")

    def test_start_passes_provider(self):
        h = _handler("POST", "/api/harness/start", {"project": "grp/sub/p", "provider": "gitlab"})
        with patch("studio.harness.start_vulnerability_harness", return_value="run") as start:
            h.do_POST()
        self.assertEqual(start.call_args.kwargs.get("provider"), "gitlab")

    def test_start_rejects_bad_provider(self):
        h = _handler("POST", "/api/harness/start", {"project": "a/b", "provider": "svn"})
        with patch("studio.harness.start_vulnerability_harness", return_value="run") as start:
            h.do_POST()
        start.assert_not_called()
        self.assertEqual(h._send_json.call_args.args[1], 400)


if __name__ == "__main__":
    unittest.main()
