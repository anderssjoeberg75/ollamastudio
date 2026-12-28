"""Icke-strängvärden i JSON får aldrig krascha hanteraren (Issue #145, punkt 1)."""
import io
import json
import unittest
from unittest.mock import MagicMock, patch

from studio.web.server import Handler


def call(method, path, body=None):
    raw = json.dumps(body or {}).encode()
    h = object.__new__(Handler)
    h.path = path
    h.headers = {"Content-Length": str(len(raw))}
    h.rfile = io.BytesIO(raw)
    h.wfile = io.BytesIO()
    h._host_ok = MagicMock(return_value=True)
    h._auth_ok = MagicMock(return_value=True)
    h._csrf_ok = MagicMock(return_value=True)
    h._send_json = MagicMock()
    getattr(h, "do_" + method)()
    return h._send_json


class NonStringJsonTests(unittest.TestCase):
    CASES = [
        ("/api/gitlab/targets", {"project": "o/r", "prod_server": 5}),
        ("/api/schedule/delete", {"id": 5}),
        ("/api/schedule/run", {"id": ["x"]}),
        ("/api/agent", {"model": 5, "messages": [{"role": "user", "content": "x"}]}),
        ("/api/chat", {"model": {"a": 1}, "messages": [{"role": "user", "content": "x"}]}),
        ("/api/gpu/unload", {"backend": 7}),
        ("/api/harness/start", {"profile": 3, "provider": []}),
        # Issue #246: fler POST-rutter med fel JSON-typ eller Infinity/NaN
        ("/api/agent/undo", {"path": 5}),
        ("/api/github/remove", {"repo": 5}),
        ("/api/github/fetch", {"repo": 5}),
        ("/api/github/fetch", {"repo": "o/r", "branch": 5}),
        ("/api/gitlab/fetch", {"repo": ["a"]}),
        ("/api/git/branch", {"name": ["x"]}),
        ("/api/git/commit", {"message": 5}),
        ("/api/git/push", {"branch": 5}),
        ("/api/schedule/jobs", {"id": 5}),
        ("/api/schedule/jobs", {"project": 5}),
        ("/api/schedule/jobs", {"project": "o/r", "run_time": 5}),
        ("/api/schedule/jobs", {"project": "o/r", "interval_hours": 1e400}),
        ("/api/schedule/jobs", {"project": "o/r", "next_run": "inf"}),
        ("/api/harness/start", {"timeout": 1e400}),
        ("/api/train/dataset", {"action": "paste", "content": 5}),
        ("/api/train/start", {"form": 5}),
        ("/api/train/export", {"run": 5}),
    ]

    def test_post_with_wrong_types_answers_json(self):
        import tempfile, os
        from studio import config
        with tempfile.TemporaryDirectory() as tmp:
            old_db = config.DB_PATH
            config.DB_PATH = os.path.join(tmp, "t.db")
            try:
                config.db_init()
                for path, body in self.CASES:
                    with self.subTest(path=path, body=body):
                        with patch("studio.web.server.schedule_delete"), \
                             patch("studio.web.server.project_target_set"), \
                             patch("studio.web.server.code_toggle_on", return_value=True), \
                             patch("studio.web.server.code_enabled", return_value=True), \
                             patch("studio.web.server.git_is_repo", return_value=True), \
                             patch("studio.web.server.train_toggle_on", return_value=True), \
                             patch("studio.web.server.github_fetch_repo", return_value=(False, "bad", "")), \
                             patch("studio.web.server.gitlab_fetch_repo", return_value=(False, "bad", "")), \
                             patch("studio.web.server.remove_local_repo", return_value=(False, "bad")), \
                             patch("studio.web.server.local_repos", return_value=[]), \
                             patch("studio.web.server.git_create_branch", return_value=(False, "bad")), \
                             patch("studio.web.server.git_commit_all", return_value=(False, "bad")), \
                             patch("studio.web.server.git_push", return_value=(False, "bad")), \
                             patch("studio.web.server.git_status_info", return_value={"repo": False}), \
                             patch("studio.harness.start_vulnerability_harness", return_value="vh-1") if path != "/api/harness/start" else patch("studio.harness.engine.VulnerabilityHarnessRunner.start"):
                            resp = call("POST", path, body)
                        self.assertTrue(resp.called)
                        status = resp.call_args.args[1] if len(resp.call_args.args) > 1 else 200
                        self.assertLess(status, 500, resp.call_args)
            finally:
                config.DB_PATH = old_db

    def test_harness_nan_min_confidence_uses_default_not_099(self):
        """Issue #246: min_confidence=NaN ska falla tillbaka på 0.60, inte 0.99."""
        from studio.harness.engine import VulnerabilityHarnessRunner
        r = VulnerabilityHarnessRunner("t-nan", "local", min_confidence=float("nan"), llm_timeout=1e400)
        self.assertAlmostEqual(r.min_confidence, 0.60)
        self.assertEqual(r.llm_timeout, 180)

    def test_send_json_never_emits_infinity_token(self):
        """Issue #246: _send_json får aldrig skriva ut ogiltig JSON som Infinity/NaN."""
        from studio.web.base import BaseHandler
        h = object.__new__(BaseHandler)
        h.wfile = io.BytesIO()
        codes = []
        h.send_response = lambda c: codes.append(c)
        h.send_header = lambda *a, **k: None
        h.end_headers = lambda *a, **k: None
        h._security_headers = lambda: None
        h._send_json({"x": float("inf")})
        raw = h.wfile.getvalue().decode("utf-8")
        self.assertNotIn("Infinity", raw)
        parsed = json.loads(raw)
        self.assertIn("error", parsed)
        self.assertEqual(codes[-1], 500)

    def test_backend_url_tolerates_non_strings(self):
        from studio.backends import backend_url
        for bad in (["a"], {"x": 1}, 5):
            with self.subTest(bad=bad):
                self.assertEqual(backend_url(bad), backend_url(None))

    def test_unexpected_exception_becomes_500_json(self):
        with patch.object(Handler, "_handle_post", side_effect=RuntimeError("boom")):
            resp = call("POST", "/api/whatever", {})
        self.assertEqual(resp.call_args.args[1], 500)
        self.assertEqual(resp.call_args.args[0], {"error": "internal error"})

    def test_unexpected_get_exception_becomes_500_json(self):
        with patch.object(Handler, "_handle_get", side_effect=RuntimeError("boom")):
            resp = call("GET", "/api/whatever")
        self.assertEqual(resp.call_args.args[1], 500)


if __name__ == "__main__":
    unittest.main()
