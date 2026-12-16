"""Åtkomstloggen escapar kontrolltecken (Issue #203)."""
import io
import unittest
from unittest.mock import patch

from studio.web.server import Handler


class AccessLogTests(unittest.TestCase):
    def test_control_characters_are_escaped(self):
        h = object.__new__(Handler)
        h.client_address = ("127.0.0.1", 5555)
        buf = io.StringIO()
        with patch("sys.stderr", buf):
            h.log_message('"%s" %s %s', "GET /a\r\x1b[2JX\nfake HTTP/1.1", "404", "-")
        out = buf.getvalue()
        self.assertEqual(out.count("\n"), 1)
        self.assertNotIn("\r", out)
        self.assertNotIn("\x1b", out)
        self.assertIn("\\x0d", out)
        self.assertIn("\\x1b", out)


if __name__ == "__main__":
    unittest.main()
