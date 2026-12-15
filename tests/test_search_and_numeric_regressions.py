"""Regression cases for failed library requests and non-finite training inputs."""
import io
import unittest
from unittest.mock import patch

import soup_train
from studio import models


class SearchAndNumericTests(unittest.TestCase):
    def test_search_retries_after_failure(self):
        models._library_cache.clear()
        response = io.BytesIO(b'<a href="/library/qwen3">qwen3</a>')
        with patch.object(models.urllib.request, "urlopen", side_effect=[OSError("offline"), response]) as urlopen:
            self.assertEqual(models.ollama_library_search("qwen3"), [])
            self.assertEqual(models.ollama_library_search("qwen3")[0]["pull"], "qwen3")
            self.assertEqual(urlopen.call_count, 2)
        models._library_cache.clear()

    def test_nonfinite_training_values_are_rejected_or_defaulted(self):
        for field in ("epochs", "max_length"):
            with self.subTest(field=field):
                errors = soup_train.validate({"base": "a/b", "data": "x", field: "inf"})
                self.assertTrue(errors)
        yaml = soup_train.build_yaml({"base": "a/b", "data": "x", "lora_r": "1e999"})
        self.assertIn("    r: 16", yaml)
