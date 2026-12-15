"""Values interpolated into inline handlers must stay JS strings (#122, #149)."""
import os
import re
import shutil
import subprocess
import unittest

APP_JS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      "studio", "web", "assets", "app.js")


def _source():
    with open(APP_JS, encoding="utf-8") as f:
        return f.read()


def _function_body(src, name):
    start = src.index("function " + name)
    depth = 0
    for i in range(src.index("{", start), len(src)):
        depth += {"{": 1, "}": -1}.get(src[i], 0)
        if depth == 0:
            return src[start:i + 1]
    raise AssertionError(name)


class InlineHandlerEscapingTests(unittest.TestCase):
    def test_no_html_escaped_values_inside_js_string_literals(self):
        src = _source()
        # esc() turns ' into &#39;, which the HTML parser decodes back before JS runs.
        self.assertIsNone(re.search(r"\\'\s*\+\s*esc\(", src))
        self.assertIsNone(re.search(r"\\'\s*\n\s*\+\s*esc\(", src))
        self.assertIsNone(re.search(r"'\$\{esc(Sch)?\(", src))
        self.assertNotIn(".replace(/'/g,\"\\\\'\")", src)

    def test_escsch_escapes_single_quotes(self):
        body = _function_body(_source(), "escSch")
        self.assertTrue("esc(" in body or "&#39;" in body)

    def test_window_open_does_not_take_server_strings_inline(self):
        src = _source()
        self.assertNotIn("window.open('${", src)
        self.assertIn("openExternal(${jsArg(job.prod_server)})", src)
        self.assertIn("/^https?:\\/\\//i.test", _function_body(src, "openExternal"))

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_js_arg_round_trips_through_html_attribute_decoding(self):
        src = _source()
        script = (_function_body(src, "esc(") if "function esc(" in src else "") + "\n" \
            + _function_body(src, "jsArg") + r"""
const evil = "a'),alert(document.domain),('\\\"</div>";
const attr = 'askAboutFile(' + jsArg(evil) + ')';
const decoded = attr.replace(/&quot;/g,'"').replace(/&#39;/g,"'").replace(/&lt;/g,'<')
  .replace(/&gt;/g,'>').replace(/&amp;/g,'&');
let got = null; const askAboutFile = v => { got = v; }; const alert = () => { throw new Error('xss'); };
eval(decoded);
if (got !== evil) throw new Error('mismatch ' + got);
if (attr.includes('"')) throw new Error('raw quote');
"""
        res = subprocess.run(["node", "-e", script], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)


class PopoutPreviewTests(unittest.TestCase):
    def test_popout_uses_sandboxed_iframe_without_same_origin(self):
        body = _function_body(_source(), "popoutPreview")
        self.assertNotIn('content="sandbox', body)
        self.assertIn('<iframe sandbox="allow-scripts', body)
        self.assertIn("esc(iframe.srcdoc)", body)
        self.assertNotIn("allow-same-origin", body)


if __name__ == "__main__":
    unittest.main()
