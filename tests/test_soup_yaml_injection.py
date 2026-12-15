"""soup.yaml får inte gå att injicera via Unicode-radbrytningar eller råa sökvägar (Issue #143)."""
import io
import json
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import soup_train as st

try:                       # PyYAML är valfritt (appen är bara stdlib); CI har det inte.
    import yaml
except ImportError:        # pragma: no cover - beror på miljön
    yaml = None

_BREAKS = ("\n", "\r", "\x85", "\u2028", "\u2029", "\x0b", "\x0c")


def top_keys(text):
    """Toppnivånycklar per rad – en injektion syns som en extra/dubblerad nyckel."""
    return [ln.split(":", 1)[0] for ln in text.split("\n") if ln and not ln.startswith((" ", "#"))]


def assert_no_breakout(tc, text):
    body = "\n".join(ln for ln in text.split("\n") if not ln.startswith("#"))
    tc.assertFalse([c for c in _BREAKS[1:] if c in body], "rå radbrytning i YAML")
    tc.assertEqual(top_keys(text).count("base"), 1)

OK = {"name": "m", "base": "Qwen/Qwen2.5-0.5B-Instruct", "data": "data/x.jsonl", "task": "sft",
      "format": "auto", "epochs": 3, "lr": "2e-5", "max_length": 1024, "quantization": "4bit"}


class SoupYamlInjectionTests(unittest.TestCase):
    def test_unicode_line_separators_rejected_and_escaped(self):
        for sep in ("\x85", " ", " ", "\x0b", "\x0c"):
            with self.subTest(sep=repr(sep)):
                form = dict(OK, quantization="4bit" + sep + "base: attacker/trojan")
                self.assertTrue(st.validate(form))
                form = dict(OK, name="x" + sep + "base: attacker/trojan", lr="2e-5" + sep + "base: a/b")
                self.assertTrue(st.validate(form))
                text = st.build_yaml(dict(OK, base="Qwen/Q" + sep + "base: attacker/trojan"))
                assert_no_breakout(self, text)
                if yaml:
                    self.assertEqual(yaml.safe_load(text)["base"], "Qwen/Q" + sep + "base: attacker/trojan")

    def test_quantization_allowlist(self):
        self.assertTrue(st.validate(dict(OK, quantization="evil")))
        for q in ("none", "4bit", "8bit", "", None):
            with self.subTest(q=q):
                self.assertEqual(st.validate(dict(OK, quantization=q)), [])

    def test_injected_quantization_cannot_change_keys(self):
        text = st.build_yaml(dict(OK, quantization="4bit\x85base: attacker/trojan"))
        assert_no_breakout(self, text)
        if yaml:
            self.assertEqual(yaml.safe_load(text)["base"], OK["base"])

    def test_absolute_data_path_is_written_relative(self):
        self.assertIn("  train: ./data/x.jsonl\n", st.build_yaml(dict(OK, data="/data/x.jsonl")))

    def test_parent_traversal_refused(self):
        with self.assertRaises(ValueError):
            st.build_yaml(dict(OK, data="../../etc/shadow"))

    def test_config_route_never_writes_invalid_yaml(self):
        from studio.web.server import Handler
        tmp = tempfile.mkdtemp()
        cfgp = os.path.join(tmp, "soup.yaml")
        body = json.dumps({"form": dict(OK, quantization="evil"), "save": True}).encode()
        h = object.__new__(Handler)
        h.path = "/api/train/config"
        h.headers = {"Content-Length": str(len(body))}
        h.rfile = io.BytesIO(body)
        h._host_ok = MagicMock(return_value=True)
        h._auth_ok = MagicMock(return_value=True)
        h._csrf_ok = MagicMock(return_value=True)
        h._send_json = MagicMock()
        with patch("studio.web.routes_train.train_resolve", return_value=cfgp), \
             patch("studio.web.routes_train.prefs_set"):
            h.do_POST()
        self.assertFalse(os.path.exists(cfgp))
        self.assertTrue(h._send_json.call_args.args[0]["errors"])


if __name__ == "__main__":
    unittest.main()
