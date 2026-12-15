"""Direct requests stay pinned even when a proxy is configured for another URL."""
import http.client
import unittest
from unittest.mock import patch
from urllib.request import Request

from studio import websearch


class ProxyPinningTests(unittest.TestCase):
    def test_proxy_environment_keeps_pinned_handlers(self):
        with patch.object(websearch.urllib.request, "getproxies", return_value={"https": "http://proxy:8080"}):
            opener = websearch._build_fetch_opener("https")
        self.assertTrue(any(isinstance(h, websearch._PinnedHTTPHandler) for h in opener.handlers))
        self.assertTrue(any(isinstance(h, websearch._PinnedHTTPSHandler) for h in opener.handlers))

    def test_http_direct_is_pinned_but_proxy_uses_standard_connection(self):
        handler = websearch._PinnedHTTPHandler()
        with patch.object(handler, "do_open") as open_connection:
            handler.http_open(Request("http://example.com/"))
            self.assertIs(open_connection.call_args.args[0], websearch._PinnedHTTPConnection)
            proxied = Request("http://example.com/")
            proxied.set_proxy("proxy.example:8080", "http")
            handler.http_open(proxied)
            self.assertIs(open_connection.call_args.args[0], http.client.HTTPConnection)

    def test_https_proxy_tunnel_uses_standard_connection(self):
        handler = websearch._PinnedHTTPSHandler()
        req = Request("https://example.com/")
        req.set_proxy("proxy.example:8080", "https")
        with patch.object(handler, "do_open") as open_connection:
            handler.https_open(req)
            self.assertIs(open_connection.call_args.args[0], http.client.HTTPSConnection)

    def test_rebinding_to_loopback_is_rejected_with_https_only_proxy(self):
        public = [(2, 1, 6, "", ("8.8.8.8", 0))]
        private = [(2, 1, 6, "", ("127.0.0.1", 0))]
        with patch.object(websearch.urllib.request, "getproxies", return_value={"https": "http://proxy:8080"}), \
                patch.object(websearch.socket, "getaddrinfo", side_effect=[public, private]), \
                patch.object(websearch.socket, "create_connection", side_effect=AssertionError("unexpected connection")) as connect:
            self.assertTrue(websearch.url_is_public("http://example.test/"))
            opener = websearch._build_fetch_opener("https")
            with self.assertRaises(ValueError):
                opener.open("http://example.test/", timeout=1)
            connect.assert_not_called()

    def test_proxy_bypass_still_rejects_rebinding(self):
        public = [(2, 1, 6, "", ("8.8.8.8", 0))]
        private = [(2, 1, 6, "", ("127.0.0.1", 0))]
        with patch.object(websearch.urllib.request, "getproxies", return_value={"http": "http://proxy:8080"}), \
                patch.object(websearch.urllib.request, "proxy_bypass", return_value=True), \
                patch.object(websearch.socket, "getaddrinfo", side_effect=[public, private]), \
                patch.object(websearch.socket, "create_connection", side_effect=AssertionError("unexpected connection")) as connect:
            self.assertTrue(websearch.url_is_public("http://example.test/"))
            opener = websearch._build_fetch_opener("http")
            with self.assertRaises(ValueError):
                opener.open("http://example.test/", timeout=1)
            connect.assert_not_called()
