"""Issue fixer must not write repository metadata or ignore OmniRoute settings (#128)."""
import json
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from studio.codex import fixer


class ProtectedTargetTests(unittest.TestCase):
    def test_git_and_github_metadata_are_rejected(self):
        with tempfile.TemporaryDirectory() as root:
            for rel in (".git/config", ".github/workflows/ci.yml", ".GitHub/x.yml", "pkg/.git/hooks/pre-commit"):
                full = os.path.join(root, rel)
                os.makedirs(os.path.dirname(full), exist_ok=True)
                open(full, "w").close()
                with self.subTest(rel=rel):
                    self.assertIsNone(fixer._safe_repo_path(root, rel))
            open(os.path.join(root, "app.py"), "w").close()
            self.assertIsNotNone(fixer._safe_repo_path(root, "app.py"))


class OmniRouteSettingsTests(unittest.TestCase):
    def test_request_uses_configured_url_and_key(self):
        settings = {"omniroute_url": "http://router.local:20128", "omniroute_api_key": "sk-test"}
        resp = MagicMock()
        resp.__enter__.return_value.read.return_value = json.dumps(
            {"choices": [{"message": {"content": "```python\nprint('fixed and long enough')\n```"}}]}).encode()
        with patch("studio.omniroute_bridge.setting_str", side_effect=lambda k: settings.get(k, "")), \
                patch.object(fixer.urllib.request, "urlopen", return_value=resp) as urlopen:
            text = fixer._ask_model("prompt")
        req = urlopen.call_args.args[0]
        self.assertEqual(req.full_url, "http://router.local:20128/v1/chat/completions")
        self.assertEqual(req.get_header("Authorization"), "Bearer sk-test")
        self.assertIn("fixed", text)


if __name__ == "__main__":
    unittest.main()
