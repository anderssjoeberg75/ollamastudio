"""TDD-tester för Vuln Harness-optimeringar: Ollama JSON/num_ctx, radnumrerat VVS-fönster, cross-file callers och riktad mutation ladder."""
import json
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from studio.harness import engine


def _resp(body):
    r = MagicMock()
    r.__enter__.return_value.read.return_value = json.dumps(body).encode("utf-8")
    return r


class HarnessOptimizationTests(unittest.TestCase):
    def test_ollama_payload_includes_json_format_and_num_ctx(self):
        captured = {}

        def fake_urlopen(req, timeout=60):
            url = req.full_url
            if url.endswith("/api/tags"):
                return _resp({"models": [{"name": "gemma4:12b"}]})
            if url.endswith("/api/ps"):
                return _resp({"models": []})
            if url.endswith("/api/generate"):
                captured["payload"] = json.loads(req.data.decode("utf-8"))
                return _resp({"response": '{"ok": true}', "eval_count": 5, "prompt_eval_count": 5})
            raise AssertionError(f"Unexpected URL: {url}")

        with patch("studio.omniroute_bridge.omniroute_enabled", return_value=False), \
             patch.object(engine.backends, "select_optimal_backend", return_value="http://127.0.0.1:11434"), \
             patch("studio.llama_bridge.detect_backend_type", return_value="ollama"), \
             patch("urllib.request.urlopen", side_effect=fake_urlopen):
            text, _ = engine._llm_chat("audit", model="auto/best-reasoning")

        self.assertEqual(text, '{"ok": true}')
        payload = captured["payload"]
        self.assertEqual(payload.get("format"), "json")
        opts = payload.get("options") or {}
        self.assertEqual(opts.get("num_ctx"), 8192)
        self.assertAlmostEqual(opts.get("temperature", 1.0), 0.1)

    def test_ollama_payload_omits_json_format_for_vdh_list_mode(self):
        captured = {}

        def fake_urlopen(req, timeout=60):
            url = req.full_url
            if url.endswith("/api/tags"):
                return _resp({"models": [{"name": "qwen3-coder:30b"}]})
            if url.endswith("/api/ps"):
                return _resp({"models": []})
            if url.endswith("/api/generate"):
                captured["payload"] = json.loads(req.data.decode("utf-8"))
                return _resp({"response": "[]", "eval_count": 2, "prompt_eval_count": 2})
            raise AssertionError(f"Unexpected URL: {url}")

        with patch("studio.omniroute_bridge.omniroute_enabled", return_value=False), \
             patch.object(engine.backends, "select_optimal_backend", return_value="http://127.0.0.1:11434"), \
             patch("studio.llama_bridge.detect_backend_type", return_value="ollama"), \
             patch("urllib.request.urlopen", side_effect=fake_urlopen):
            text, _ = engine._llm_chat("hunt", model="auto/best-coding")

        self.assertEqual(text, "[]")
        self.assertNotIn("format", captured["payload"])

    def test_normalize_vdh_items_unwraps_object_wrappers(self):
        one = {"title": "SQLi", "problem": "Unsanitized input"}
        self.assertEqual(engine._normalize_vdh_items([one]), [one])
        self.assertEqual(engine._normalize_vdh_items({"vulnerabilities": [one]}), [one])
        self.assertEqual(engine._normalize_vdh_items({"findings": [one]}), [one])
        self.assertEqual(engine._normalize_vdh_items(one), [one])
        self.assertEqual(engine._normalize_vdh_items({}), [])

    def test_read_numbered_window_centers_on_deep_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            fp = os.path.join(tmp, "big.py")
            lines = [f"x_{i} = {i}  # padding {'a' * 40}" for i in range(1, 501)]
            lines[449] = "os.system(user_cmd)  # LINE 450 VULN"
            with open(fp, "w", encoding="utf-8") as fh:
                fh.write("\n".join(lines))

            snippet = engine._read_numbered_window(tmp, "big.py", center_line=450, max_chars=4000)
            self.assertIn("450: os.system(user_cmd)", snippet)
            self.assertNotIn("1: x_1 =", snippet)

    def test_find_callers_surfaces_importing_route_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "services"))
            os.makedirs(os.path.join(tmp, "routes"))
            with open(os.path.join(tmp, "services", "llm_client.py"), "w", encoding="utf-8") as fh:
                fh.write("def run_cmd(x): pass\n")
            with open(os.path.join(tmp, "routes", "api.py"), "w", encoding="utf-8") as fh:
                fh.write("from services.llm_client import run_cmd\n@app.post('/run')\ndef ep(): run_cmd(req)\n")

            callers = engine._find_callers(tmp, "services/llm_client.py", max_hits=5)
            self.assertTrue(any("routes/api.py" in c for c in callers), f"Expected routes/api.py in {callers}")

    def test_mutation_ladder_skipped_for_secrets_and_config(self):
        self.assertFalse(engine._should_include_mutation_ladder("Configuration & Secrets Exposure"))
        self.assertFalse(engine._should_include_mutation_ladder("Dependency & Supply-Chain Risk"))
        self.assertTrue(engine._should_include_mutation_ladder("Injection & Input Validation"))
        self.assertTrue(engine._should_include_mutation_ladder("Data Access & Injection"))


if __name__ == "__main__":
    unittest.main()
