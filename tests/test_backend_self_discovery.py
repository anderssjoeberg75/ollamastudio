"""Backend discovery must not select the Studio server itself."""
import unittest
from unittest.mock import MagicMock, patch

from studio import backends, config
from studio.web.base import BaseHandler


class BackendSelfDiscoveryTests(unittest.TestCase):
    @patch.object(config, "LISTEN_HOST", "127.0.0.1")
    @patch.object(config, "LISTEN_PORT", 8080)
    @patch.object(config, "setting_bool", return_value=True)
    @patch.object(backends, "_backend_is_alive", return_value=True)
    def test_autodiscovery_skips_local_studio(self, alive, setting):
        with patch.object(backends, "BACKENDS", [{"label": "Ollama", "url": "http://localhost:11434"}]):
            self.assertNotEqual(backends.select_optimal_backend(), "http://localhost:8080")

    @patch.object(config, "LISTEN_HOST", "127.0.0.1")
    @patch.object(config, "LISTEN_PORT", 8080)
    def test_local_addresses_are_recognized(self):
        for url in ("http://localhost:8080", "http://127.0.0.2:8080", "http://[::1]:8080"):
            with self.subTest(url=url):
                self.assertTrue(backends._is_self(url))
        self.assertFalse(backends._is_self("http://example.com:8080"))

    def test_health_probe_rejects_studio_marker(self):
        response = MagicMock(status=200)
        response.headers = {"X-Ollama-Studio": "1"}
        response.__enter__.return_value = response
        with patch.object(backends.urllib.request, "urlopen", return_value=response):
            self.assertFalse(backends._backend_is_alive("http://remote:8080"))

    def test_all_http_responses_have_studio_marker(self):
        handler = object.__new__(BaseHandler)
        with patch.object(handler, "send_header") as send, \
                patch("http.server.BaseHTTPRequestHandler.end_headers"):
            handler.end_headers()
        send.assert_any_call("X-Ollama-Studio", "1")

    @patch.object(config, "setting_bool", return_value=False)
    @patch.object(backends, "_backend_is_alive", return_value=False)
    def test_studio_marker_cannot_be_returned_as_fallback(self, alive, setting):
        response = MagicMock(status=200)
        response.headers = {"X-Ollama-Studio": "1"}
        response.__enter__.return_value = response
        with patch.object(backends, "BACKENDS", [{"url": "http://remote:8080"}]), \
                patch.object(backends, "PRIMARY", {"url": "http://remote:8080"}), \
                patch.object(backends.urllib.request, "urlopen", return_value=response):
            with self.assertRaisesRegex(ValueError, "points to Ollama Studio"):
                backends.select_optimal_backend()
