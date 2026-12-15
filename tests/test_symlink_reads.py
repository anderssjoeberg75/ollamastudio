"""Search, analysis and harness must not read outside the tree or hang on FIFOs (#136, #151)."""
import os
import shutil
import tempfile
import threading
import unittest
from unittest.mock import patch

from studio.codex import analyze, workspace
from studio.harness.engine import VulnerabilityHarnessRunner


@unittest.skipUnless(hasattr(os, "mkfifo") and hasattr(os, "symlink"), "needs POSIX")
class OutsideReadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "ws")
        os.mkdir(self.root)
        secret = os.path.join(self.tmp, "creds")
        with open(secret, "w") as f:
            f.write("AWS_SECRET=hunter2 SECRET\ndef secret_fn():\n    pass\n")
        os.symlink(secret, os.path.join(self.root, "notes.txt"))
        os.symlink(secret, os.path.join(self.root, "auth_config.py"))
        os.mkfifo(os.path.join(self.root, "x.py"))
        with open(os.path.join(self.root, "ok.py"), "w") as f:
            f.write("def visible():\n    return 'SECRET-free'\n")

    def _bounded(self, fn):
        out = {}
        t = threading.Thread(target=lambda: out.setdefault("v", fn()), daemon=True)
        t.start()
        t.join(5)
        self.assertFalse(t.is_alive(), "hung on a FIFO")
        return out["v"]

    def test_ws_search_skips_links_and_fifos(self):
        with patch.object(workspace, "code_workspace_root", return_value=self.root):
            res = self._bounded(lambda: workspace.ws_search("hunter2"))
        self.assertEqual(res["hits"], [])

    def test_analyze_skips_links_and_fifos(self):
        with patch.object(analyze, "code_workspace_root", return_value=self.root):
            analyze._cache.clear() if hasattr(analyze, "_cache") and isinstance(analyze._cache, dict) else None
            res = self._bounded(lambda: analyze.analyze(force=True) if "force" in analyze.analyze.__code__.co_varnames
                                else analyze.analyze())
        self.assertNotIn("auth_config.py", res["symbols"])
        self.assertIn("ok.py", res["symbols"])

    def test_harness_never_collects_or_reads_outside_files(self):
        runner = VulnerabilityHarnessRunner(run_id="r", project="local", use_skills=False)
        files = self._bounded(lambda: runner._collect_source_files(self.root))
        self.assertEqual(files, ["ok.py"])
        prompts = []

        def chat(messages, *a, **k):
            prompts.append(str(messages))
            return "[]", 1
        units = [{"path": p, "attack_class": "injection"} for p in ("auth_config.py", "x.py", "ok.py")]
        with patch("studio.harness.engine._llm_chat", side_effect=chat):
            self._bounded(lambda: runner._execute_vdh_hunting(self.root, units))
            self._bounded(lambda: runner._execute_vvs_validation(
                self.root, [{"title": "t", "file": "auth_config.py"}, {"title": "u", "file": "x.py"}]))
            self._bounded(lambda: runner._specialist_attack_class(self.root, "auth_config.py"))
        self.assertFalse([p for p in prompts if "hunter2" in p])


if __name__ == "__main__":
    unittest.main()
