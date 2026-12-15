"""CSRF check must compare scheme, host and port, not just the hostname (#121)."""
import unittest
from unittest.mock import MagicMock, patch

from studio.web.base import BaseHandler


def _ok(headers):
    handler = MagicMock()
    handler.headers = headers
    with patch("studio.web.base.TOKEN", ""):
        return BaseHandler._csrf_ok(handler)


class CsrfOriginTests(unittest.TestCase):
    def test_other_port_or_scheme_is_rejected(self):
        self.assertFalse(_ok({"Host": "localhost:8080", "Origin": "http://localhost:3000"}))
        self.assertFalse(_ok({"Host": "localhost:8080", "Origin": "https://localhost:8080"}))
        self.assertFalse(_ok({"Host": "localhost:8080", "Referer": "http://localhost:3000/x"}))
        self.assertFalse(_ok({"Host": "localhost", "Origin": "http://localhost:8080"}))

    def test_same_site_fetch_metadata_is_rejected(self):
        self.assertFalse(_ok({"Host": "localhost:8080", "Sec-Fetch-Site": "same-site",
                              "X-Requested-With": "ollama-studio"}))

    def test_same_origin_is_allowed(self):
        self.assertTrue(_ok({"Host": "localhost:8080", "Origin": "http://localhost:8080"}))
        self.assertTrue(_ok({"Host": "localhost", "Origin": "http://localhost:80"}))
        self.assertTrue(_ok({"Host": "localhost:8080", "Origin": "http://localhost:8080",
                             "Sec-Fetch-Site": "same-origin"}))
        self.assertTrue(_ok({"Host": "127.0.0.1:8080"}))

    def test_tls_terminating_proxy_is_supported(self):
        self.assertTrue(_ok({"Host": "localhost", "Origin": "https://localhost",
                             "X-Forwarded-Proto": "https"}))


if __name__ == "__main__":
    unittest.main()
