"""Hårdvarufiltret i modellistan (app.js) – körs på riktigt i node (hoppas över utan node)."""
import json
import os
import re
import shutil
import subprocess
import unittest

APP_JS = os.path.join(os.path.dirname(__file__), "..", "studio", "web", "assets", "app.js")
GB = 1024 ** 3


def fit_block():
    with open(APP_JS, encoding="utf-8") as f:
        src = f.read()
    m = re.search(r"/\* MODELFIT:BEGIN.*?\*/(.*?)/\* MODELFIT:END \*/", src, re.S)
    return m.group(1) if m else None


@unittest.skipUnless(shutil.which("node"), "node saknas")
class ModelFitJsTests(unittest.TestCase):
    def run_js(self, expr):
        block = fit_block()
        self.assertIsNotNone(block, "MODELFIT-blocket saknas i app.js")
        out = subprocess.run(["node", "-e", block + "\nconsole.log(JSON.stringify(" + expr + "));"],
                             capture_output=True, text=True, timeout=20)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def model(self, *gbs, cloud_only=False):
        return {"pull": "m", "cloud_only": cloud_only,
                "variants": [{"tag": "%db" % g, "pull": "m:%db" % g, "est_bytes": int(g * GB)} for g in gbs]}

    def test_variant_fit_classes(self):
        hw = {"vram": 8 * GB, "ram": 32 * GB}
        self.assertEqual(self.run_js("variantFit(%d, %s)" % (5 * GB, json.dumps(hw))), "gpu")
        self.assertEqual(self.run_js("variantFit(%d, %s)" % (12 * GB, json.dumps(hw))), "slow")
        self.assertEqual(self.run_js("variantFit(%d, %s)" % (60 * GB, json.dumps(hw))), "no")
        cpu = {"vram": 0, "ram": 16 * GB}
        self.assertEqual(self.run_js("variantFit(%d, %s)" % (5 * GB, json.dumps(cpu))), "cpu")
        self.assertEqual(self.run_js("variantFit(%d, %s)" % (11 * GB, json.dumps(cpu))), "slow")
        self.assertEqual(self.run_js("variantFit(0, %s)" % json.dumps(hw)), "unknown")

    def test_model_kept_if_any_variant_runs_optimally(self):
        hw = json.dumps({"vram": 8 * GB, "ram": 32 * GB})
        self.assertTrue(self.run_js("modelRunsOptimally(%s, %s, 0)" % (json.dumps(self.model(3, 40)), hw)))
        self.assertFalse(self.run_js("modelRunsOptimally(%s, %s, 0)" % (json.dumps(self.model(20, 40)), hw)))

    def test_cloud_only_never_optimal_and_unknown_size_kept(self):
        hw = json.dumps({"vram": 8 * GB, "ram": 32 * GB})
        self.assertFalse(self.run_js("modelRunsOptimally(%s, %s, 0)"
                                     % (json.dumps(self.model(cloud_only=True)), hw)))
        self.assertTrue(self.run_js("modelRunsOptimally(%s, %s, 0)" % (json.dumps(self.model()), hw)))
        # Utan varianter (Hugging Face) används den uppskattade storleken.
        self.assertFalse(self.run_js("modelRunsOptimally(%s, %s, %d)" % (json.dumps(self.model()), hw, 50 * GB)))

    def test_best_variant_is_largest_optimal(self):
        hw = json.dumps({"vram": 8 * GB, "ram": 32 * GB})
        self.assertEqual(self.run_js("bestVariant(%s, %s).pull" % (json.dumps(self.model(1, 3, 6, 20)), hw)), "m:6b")
        self.assertIsNone(self.run_js("bestVariant(%s, %s)" % (json.dumps(self.model(20)), hw)))


if __name__ == "__main__":
    unittest.main()
