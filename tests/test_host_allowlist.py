"""Reject untrusted Host headers before processing HTTP requests."""
import http.client
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from studio.web import base
from studio.web.server import Handler


class HostAllowlistTests(unittest.TestCase):
    def test_only_configured_or_loopback_hosts_are_allowed(self):
        with patch.object(base, "_ALLOWED_HOSTS", {"localhost", "127.0.0.1", "::1", "studio.lan"}):
            for host in ("localhost", "127.0.0.1:8080", "[::1]:8080", "studio.lan:8080"):
                with self.subTest(host=host):
                    self.assertTrue(base._is_allowed_host(host))
            for host in ("", "evil.example:8080", "192.0.2.3:8080", "[::1]evil", "localhost:bad", "user@localhost"):
                with self.subTest(host=host):
                    self.assertFalse(base._is_allowed_host(host))

    def test_untrusted_http_get_and_post_are_rejected(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with patch("studio.web.server.settings_set") as save, \
                    patch("studio.web.server.settings_public", return_value={}):
                self._check_requests_rejected(server)
                save.assert_not_called()
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def _check_requests_rejected(self, server):
        for method in ("GET", "POST"):
            with self.subTest(method=method):
                conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
                try:
                    conn.request(method, "/api/settings", body="{}" if method == "POST" else None,
                                 headers={"Host": "evil.example:8080", "Origin": "http://evil.example:8080"})
                    response = conn.getresponse()
                    self.assertEqual(response.status, 403)
                    response.read()
                finally:
                    conn.close()
