"""Hela Ollama-biblioteket ska kunna listas dynamiskt, med varianter och förmågor."""
import os
import unittest
from unittest.mock import patch

from studio import models

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "ollama_library_sample.html")


def sample():
    with open(FIXTURE, encoding="utf-8") as f:
        return f.read()


class ParseLibraryTests(unittest.TestCase):
    def setUp(self):
        self.byname = {m["pull"]: m for m in models.parse_library_page(sample())}

    def test_every_model_and_all_variants(self):
        self.assertEqual(set(self.byname), {"qwen3", "mixtral", "gemma3n", "kimi-k2.6",
                                            "nomic-embed-text", "llava"})
        self.assertEqual(self.byname["qwen3"]["sizes"],
                         ["0.6b", "1.7b", "4b", "8b", "14b", "30b", "32b", "235b"])
        self.assertEqual(self.byname["mixtral"]["sizes"], ["8x7b", "8x22b"])
        self.assertEqual(self.byname["gemma3n"]["sizes"], ["e2b", "e4b"])

    def test_capabilities_pulls_and_cloud(self):
        q = self.byname["qwen3"]
        self.assertEqual(q["capabilities"], ["tools", "thinking"])
        self.assertGreater(q["pulls"], 1_000_000)
        self.assertTrue(q["desc"].startswith("Qwen3"))
        k = self.byname["kimi-k2.6"]
        self.assertTrue(k["cloud_only"])
        self.assertEqual(k["sizes"], [])
        self.assertIn("embedding", self.byname["nomic-embed-text"]["capabilities"])
        self.assertFalse(q["cloud_only"])

    def test_variants_carry_size_estimates(self):
        v = {x["tag"]: x for x in self.byname["qwen3"]["variants"]}
        self.assertEqual(v["8b"]["pull"], "qwen3:8b")
        self.assertAlmostEqual(v["8b"]["params_b"], 8.0)
        self.assertGreater(v["8b"]["est_bytes"], 4 * 1024**3)
        self.assertLess(v["8b"]["est_bytes"], 7 * 1024**3)
        mix = {x["tag"]: x for x in self.byname["mixtral"]["variants"]}
        self.assertGreater(mix["8x7b"]["params_b"], 40)
        g = {x["tag"]: x for x in self.byname["gemma3n"]["variants"]}
        self.assertGreater(g["e2b"]["params_b"], 2)
        self.assertEqual(self.byname["nomic-embed-text"]["variants"], [])   # storlek okänd
        self.assertEqual(models.variant_params("101m"), 0.101)


class LibraryEndpointDataTests(unittest.TestCase):
    def setUp(self):
        models._full_library_cache.clear()

    def test_fetches_once_and_caches(self):
        with patch.object(models, "_fetch_library_html", return_value=sample()) as fetch:
            a = models.ollama_library_all()
            b = models.ollama_library_all()
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(a["source"], "ollama.com")
        self.assertEqual(len(a["models"]), 6)
        self.assertEqual(a, b)

    def test_falls_back_to_builtin_catalog_offline(self):
        with patch.object(models, "_fetch_library_html", side_effect=OSError("offline")):
            r = models.ollama_library_all()
        self.assertEqual(r["source"], "builtin")
        self.assertTrue(r["models"])
        self.assertTrue(all(m.get("variants") for m in r["models"]))

    def test_broken_page_falls_back(self):
        with patch.object(models, "_fetch_library_html", return_value="<html>nothing</html>"):
            self.assertEqual(models.ollama_library_all()["source"], "builtin")

    def test_route(self):
        import io
        from unittest.mock import MagicMock
        from studio.web.server import Handler
        h = object.__new__(Handler)
        h.path = "/api/library"
        h.headers = {}
        h.rfile = io.BytesIO(b"")
        h._host_ok = MagicMock(return_value=True)
        h._auth_ok = MagicMock(return_value=True)
        h._send_json = MagicMock()
        with patch.object(models, "_fetch_library_html", return_value=sample()):
            h.do_GET()
        self.assertEqual(len(h._send_json.call_args.args[0]["models"]), 6)


if __name__ == "__main__":
    unittest.main()
