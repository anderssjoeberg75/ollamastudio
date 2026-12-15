"""soup.yaml får inte gå att injicera via Unicode-radbrytningar eller råa sökvägar (Issue #143)."""
import io
import json
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import yaml

import soup_train as st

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
                doc = yaml.safe_load(st.build_yaml(dict(OK, base="Qwen/Q" + sep + "base: attacker/trojan")))
                self.assertEqual(doc["base"], "Qwen/Q" + sep + "base: attacker/trojan")

    def test_quantization_allowlist(self):
        self.assertTrue(st.validate(dict(OK, quantization="evil")))
        for q in ("none", "4bit", "8bit", "", None):
            with self.subTest(q=q):
                self.assertEqual(st.validate(dict(OK, quantization=q)), [])

    def test_injected_quantization_cannot_change_keys(self):
        doc = yaml.safe_load(st.build_yaml(dict(OK, quantization="4bit\x85base: attacker/trojan")))
        self.assertEqual(doc["base"], OK["base"])

    def test_absolute_data_path_is_written_relative(self):
        doc = yaml.safe_load(st.build_yaml(dict(OK, data="/data/x.jsonl")))
        self.assertEqual(doc["data"]["train"], "./data/x.jsonl")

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
