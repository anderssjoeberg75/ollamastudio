"""Total tidsgräns på fetch_page_text mot långsamt sipprande svar (Issue #271)."""
import http.server
import threading
import time
import unittest
from unittest.mock import patch

from studio import websearch


class _TrickleHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", "40")
        self.end_headers()
        for _ in range(40):
            try:
                self.wfile.write(b"a")
                self.wfile.flush()
            except OSError:
                return
            time.sleep(0.3)

    def log_message(self, fmt, *args):
        pass


class FetchPageDeadlineTests(unittest.TestCase):
    def test_trickling_server_respects_total_timeout(self):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _TrickleHandler)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        url = f"http://127.0.0.1:{port}/slow"
        websearch._page_cache.clear()
        with patch.object(websearch, "_ip_is_safe_public", return_value=True):
            t0 = time.monotonic()
            got = websearch.fetch_page_text(url, timeout=1)
            elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 3.0, f"fetch_page_text tog {elapsed:.1f}s trots timeout=1")
        self.assertIsInstance(got, str)


if __name__ == "__main__":
    unittest.main()
