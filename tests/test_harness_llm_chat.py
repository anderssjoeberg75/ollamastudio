"""Harnessens _llm_chat håller alltid sitt (text, tokens)-kontrakt och följer OmniRoute-inställningarna (Issue #197)."""
import json
import unittest
from unittest.mock import MagicMock, patch

from studio.harness import engine


def _resp(body):
    r = MagicMock()
    r.__enter__.return_value.read.return_value = json.dumps(body).encode()
    return r


class LlmChatContractTests(unittest.TestCase):
    def setUp(self):
        p = patch("studio.omniroute_bridge.omniroute_enabled", return_value=False)
        p.start()
        self.addCleanup(p.stop)

    def test_error_body_from_llama_server_returns_empty_pair(self):
        with patch.object(engine.backends, "select_optimal_backend", return_value="http://l"), \
             patch("studio.llama_bridge.detect_backend_type", return_value="llama_server"), \
             patch.object(engine.urllib.request, "urlopen", return_value=_resp({"error": {}})):
            self.assertEqual(engine._llm_chat("p"), ("", 0))

    def test_backend_selection_failure_returns_empty_pair(self):
        with patch.object(engine.backends, "select_optimal_backend", side_effect=RuntimeError("none")):
            self.assertEqual(engine._llm_chat("p"), ("", 0))


class LlmChatOmniRouteTests(unittest.TestCase):
    def test_uses_ui_settings_and_api_key(self):
        values = {"omniroute_url": "https://gw.example/v1", "omniroute_api_key": "k"}
        with patch("studio.omniroute_bridge.omniroute_enabled", return_value=True), \
             patch("studio.omniroute_bridge.setting_str", side_effect=lambda k: values.get(k, "")), \
             patch.object(engine.urllib.request, "urlopen",
                          return_value=_resp({"choices": [{"message": {"content": "hi"}}],
                                              "usage": {"total_tokens": 7}})) as op:
            self.assertEqual(engine._llm_chat("p"), ("hi", 7))
        req = op.call_args.args[0]
        self.assertEqual(req.full_url, "https://gw.example/v1/chat/completions")
        self.assertEqual(req.get_header("Authorization"), "Bearer k")


if __name__ == "__main__":
    unittest.main()
