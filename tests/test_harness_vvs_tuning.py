"""TDD-tester för VVS-tuning (min_confidence, strict_gate, timeout, <think>-stripping och Ollama-modellval)."""
import json
import unittest
from unittest.mock import MagicMock, patch

from studio.harness import engine


def _resp(body):
    r = MagicMock()
    r.__enter__.return_value.read.return_value = json.dumps(body).encode("utf-8")
    return r


class HarnessVvsTuningTests(unittest.TestCase):
    def test_extract_json_strips_think_tags_with_braces(self):
        runner = engine.VulnerabilityHarnessRunner(run_id="t1", project="local", use_skills=False)
        raw = '<think>Checking {foo: bar} in code...</think>\n```json\n{"verdict": "confirmed", "calculated_confidence": 0.85}\n```'
        parsed = runner._extract_json(raw)
        self.assertIsInstance(parsed, dict)
        self.assertEqual(parsed.get("verdict"), "confirmed")

    def test_ollama_fallback_picks_model_and_respects_timeout(self):
        captured = {}

        def fake_urlopen(req, timeout=60):
            url = req.full_url
            if url.endswith("/api/tags"):
                return _resp({"models": [{"name": "qwen3-coder:30b"}, {"name": "gemma4:12b"}]})
            if url.endswith("/api/ps"):
                return _resp({"models": []})
            if url.endswith("/api/generate"):
                captured["payload"] = json.loads(req.data.decode("utf-8"))
                captured["timeout"] = timeout
                return _resp({"response": "ok", "eval_count": 3, "prompt_eval_count": 4})
            raise AssertionError(f"Unexpected URL: {url}")

        with patch("studio.omniroute_bridge.omniroute_enabled", return_value=False), \
             patch.object(engine.backends, "select_optimal_backend", return_value="http://127.0.0.1:11434"), \
             patch("studio.llama_bridge.detect_backend_type", return_value="ollama"), \
             patch("urllib.request.urlopen", side_effect=fake_urlopen):
            text, tokens = engine._llm_chat("check", model="auto/best-reasoning", timeout=50)

        self.assertEqual(text, "ok")
        self.assertEqual(tokens, 7)
        self.assertEqual(captured["payload"].get("model"), "gemma4:12b")
        self.assertGreaterEqual(captured["timeout"], 180)

    def test_dynamic_model_selection_separates_vdh_coder_and_vvs_reasoner(self):
        models = [
            {"name": "qwen2.5-coder:14b"},
            {"name": "qwen3.5:9b"},
            {"name": "WhiteRabbitNeo/WhiteRabbitNeo-2.5-Qwen-2.5-Coder-7B:latest"},
        ]

        def fake_urlopen(req, timeout=5):
            if req.full_url.endswith("/api/tags"):
                return _resp({"models": models})
            return _resp({"models": []})

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            vdh = engine._pick_ollama_model("http://127.0.0.1:11434", "auto/best-coding")
            vvs = engine._pick_ollama_model("http://127.0.0.1:11434", "auto/best-reasoning")

        self.assertEqual(vdh, "qwen2.5-coder:14b")
        self.assertEqual(vvs, "qwen3.5:9b")

    @patch("studio.harness.engine._llm_chat")
    def test_min_confidence_and_relaxed_gate_confirm_backend_finding(self, chat):
        # Backend service file: direct_entrypoint=0.2 (would fail Q1 in strict_gate=True),
        # calculated_confidence=0.60 (would fail default 0.70, passes 0.55).
        chat.return_value = (json.dumps({
            "verdict": "confirmed",
            "taint_confirms_flow": 0.8,
            "no_sanitization_found": 0.8,
            "direct_entrypoint": 0.2,
            "exploitation_feasibility": 0.4,
            "calculated_confidence": 0.60,
            "poc": "call service(user_input)",
            "reasoning": "Real injection in backend helper called by API route.",
        }), 10)
        cand = {"id": "CAND-1", "title": "Command Injection in helper", "cwe": "CWE-78", "file": ""}

        # Relaxed mode (min_confidence=0.55, strict_gate=False) -> confirmed
        r_relaxed = engine.VulnerabilityHarnessRunner(
            run_id="t2", project="local", use_skills=False, min_confidence=0.55, strict_gate=False
        )
        conf, rej = r_relaxed._execute_vvs_validation(".", [dict(cand)])
        self.assertEqual(len(conf), 1)
        self.assertEqual(len(rej), 0)

        # Strict mode (min_confidence=0.70, strict_gate=True) -> rejected
        r_strict = engine.VulnerabilityHarnessRunner(
            run_id="t3", project="local", use_skills=False, min_confidence=0.70, strict_gate=True
        )
        conf2, rej2 = r_strict._execute_vvs_validation(".", [dict(cand)])
        self.assertEqual(len(conf2), 0)
        self.assertEqual(len(rej2), 1)


if __name__ == "__main__":
    unittest.main()
