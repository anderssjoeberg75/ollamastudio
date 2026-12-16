"""Inga stilmallar eller typsnitt från tredje part; de serveras lokalt (Issue #202)."""
import io
import os
import re
import unittest
from unittest.mock import MagicMock

from studio.web.server import Handler

ASSETS = os.path.join(os.path.dirname(__file__), "..", "studio", "web", "assets")


class _Out(io.BytesIO):
    pass


def _get(path):
    h = object.__new__(Handler)
    h.path = path
    h.headers = {}
    h.rfile = io.BytesIO(b"")
    h.wfile = _Out()
    h._host_ok = MagicMock(return_value=True)
    h._auth_ok = MagicMock(return_value=True)
    h.sent = {}
    h.status = []
    h.send_response = lambda code, *a: h.status.append(code)
    h.send_header = lambda k, v: h.sent.__setitem__(k, v)
    h.end_headers = lambda: None
    h.send_error = lambda code, *a: h.status.append(code)
    h._send_json = lambda obj, code=200: h.status.append(code)
    h.do_GET()
    return h


class VendoredAssetTests(unittest.TestCase):
    def test_page_loads_no_external_stylesheets_or_fonts(self):
        page = open(os.path.join(ASSETS, "page.html"), encoding="utf-8").read()
        self.assertEqual(re.findall(r'<link[^>]+href="https?://[^"]+"', page), [])
        css = open(os.path.join(ASSETS, "styles.css"), encoding="utf-8").read()
        self.assertNotRegex(css, r"@import\s+url\(\s*['\"]?https?://")

    def test_vendor_files_are_served_with_types(self):
        for name, ctype in (("phosphor-regular.css", "text/css"), ("fonts.css", "text/css"),
                            ("Phosphor.woff2", "font/woff2")):
            with self.subTest(name=name):
                h = _get("/vendor/" + name)
                self.assertEqual(h.status[0], 200)
                self.assertTrue(h.sent["Content-Type"].startswith(ctype))
                self.assertTrue(h.wfile.getvalue())

    def test_vendor_route_refuses_anything_else(self):
        for path in ("/vendor/../app.js", "/vendor/licenses/phosphor-LICENSE", "/vendor/%2e%2e/page.html",
                     "/vendor/nope.css", "/vendor/x.js"):
            with self.subTest(path=path):
                self.assertNotEqual(_get(path).status[0], 200)

    def test_csp_has_style_and_font_sources(self):
        h = _get("/vendor/fonts.css")
        csp = h.sent.get("Content-Security-Policy", "")
        self.assertIn("style-src", csp)
        self.assertIn("font-src", csp)


if __name__ == "__main__":
    unittest.main()
