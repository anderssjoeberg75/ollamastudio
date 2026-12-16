"""Frontend: issue-fixens slutlägen och chipet "Trust writes" (Issue #198 A och C)."""
import json
import os
import re
import shutil
import subprocess
import unittest

APP_JS = os.path.join(os.path.dirname(__file__), "..", "studio", "web", "assets", "app.js")


def _function_body(src, name):
    m = re.search(r"(async\s+)?function " + re.escape(name) + r"\(", src)
    if not m:
        raise AssertionError("missing function " + name)
    depth = 0
    for i in range(src.index("{", m.start()), len(src)):
        depth += {"{": 1, "}": -1}.get(src[i], 0)
        if depth == 0:
            return src[m.start():i + 1]


STUBS = r"""
const toasts = []; const calls = [];
function toast(msg, kind){ toasts.push([String(msg), kind]); }
function addCumulativeTokens(){}
function loadGhIssues(){ calls.push('reload'); }
function setTimeout(fn){ calls.push('timeout'); }
const _lastFixTokens = {};
const btn = {disabled: true, className: '', innerHTML: '', textContent: ''};
const document = {getElementById(){ return null; }, querySelectorAll(){ return []; }};
"""


@unittest.skipUnless(shutil.which("node"), "node saknas")
class FixStatusTests(unittest.TestCase):
    def run_poll(self, response):
        src = open(APP_JS, encoding="utf-8").read()
        code = STUBS + _function_body(src, "pollIssueFix") + """
async function api(){ return %s; }
pollIssueFix('f', 'o/r', 7, btn).then(()=>console.log(JSON.stringify({toasts, calls, btn})));
""" % response
        out = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=20)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def job(self, **job):
        return "{ok: true, async json(){ return %s; }}" % json.dumps({"job": dict({"tokens_used": 0, "stage": "done",
                                                                                     "progress": 100}, **job)})

    def test_needs_review_with_passing_tests_is_success(self):
        r = self.run_poll(self.job(status="needs_review", test_passed=True))
        self.assertTrue(r["btn"]["disabled"])
        self.assertNotIn("Retry", r["btn"]["innerHTML"] + r["btn"]["textContent"])
        self.assertNotIn("danger", [k for _, k in r["toasts"]])
        self.assertFalse(any("closed" in m.lower() for m, _ in r["toasts"]))

    def test_needs_review_with_failing_tests_warns_and_allows_retry(self):
        r = self.run_poll(self.job(status="needs_review", test_passed=False))
        self.assertFalse(r["btn"]["disabled"])
        self.assertIn("warning", [k for _, k in r["toasts"]])

    def test_error_status_is_failure(self):
        r = self.run_poll(self.job(status="error", log="x\nboom"))
        self.assertIn("danger", [k for _, k in r["toasts"]])

    def test_http_error_resets_button_instead_of_spinning(self):
        r = self.run_poll("{ok: false, status: 404, async json(){ return {}; }}")
        self.assertFalse(r["btn"]["disabled"])
        self.assertTrue(r["toasts"])


class TrustWritesChipTests(unittest.TestCase):
    def test_chip_changes_the_real_permission_mode(self):
        src = open(APP_JS, encoding="utf-8").read()
        self.assertNotIn("trustWritesActive", src)
        body = _function_body(src, "toggleTrustWrites")
        self.assertIn("/api/agent/mode", body)
        self.assertIn("cfg.code_mode", body)


if __name__ == "__main__":
    unittest.main()
