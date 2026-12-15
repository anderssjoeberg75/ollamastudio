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
        ("/api/harness/start", {"pentest_mode": 3, "pentest_authorized_by": []}),
    ]

    def test_post_with_wrong_types_answers_json(self):
        for path, body in self.CASES:
            with self.subTest(path=path):
                with patch("studio.web.server.schedule_delete"), \
                     patch("studio.web.server.project_target_set"), \
                     patch("studio.web.server.code_toggle_on", return_value=True):
                    resp = call("POST", path, body)
                self.assertTrue(resp.called)
                status = resp.call_args.args[1] if len(resp.call_args.args) > 1 else 200
                self.assertLess(status, 500, resp.call_args)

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
