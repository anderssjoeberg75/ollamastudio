"""Changing a service origin must not carry its previous credentials along."""
import os
import tempfile
import unittest
from unittest.mock import patch

from studio import config


class SecretHostBindingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.old_db, self.old_cache = config.DB_PATH, config._settings_db
        config.DB_PATH = os.path.join(self.tmp.name, "settings.db")
        config._settings_db = {}
        self.addCleanup(setattr, config, "DB_PATH", self.old_db)
        self.addCleanup(setattr, config, "_settings_db", self.old_cache)
        config.db_init()

    def test_blank_secret_does_not_follow_a_new_host(self):
        for url_key, secret_key in (("gitlab_url", "gitlab_token"),
                                    ("mem0_base_url", "mem0_api_key"),
                                    ("sec_target_url", "sec_target_token")):
            with self.subTest(url_key=url_key):
                config.settings_set({url_key: "https://old.example", secret_key: "secret"})
                config.settings_set({url_key: "https://new.example", secret_key: " "})
                self.assertEqual(config.setting_str(secret_key), "")

    def test_environment_secret_does_not_follow_new_host(self):
        with patch.dict(os.environ, {"OLLAMA_STUDIO_GITLAB_URL": "https://old.example",
                                     "GITLAB_TOKEN": "environment-secret"}):
            self.assertEqual(config.setting_str("gitlab_token"), "environment-secret")
            config.settings_set({"gitlab_url": "https://new.example"})
            self.assertEqual(config.setting_str("gitlab_token"), "")

    def test_project_secret_kept_for_same_origin_and_cleared_for_new_host(self):
        config.project_target_set("g/p", "https://old.example/a", "secret")
        config.project_target_set("g/p", "https://old.example/b", None)
        self.assertEqual(config.project_target_get("g/p")["prod_token"], "secret")
        config.project_target_set("g/p", "https://new.example/b", None)
        self.assertEqual(config.project_target_get("g/p")["prod_token"], "")

    def test_downgrade_or_port_change_clears_secret(self):
        for new_url in ("http://old.example/path", "https://old.example:8443/path"):
            with self.subTest(new_url=new_url):
                config.settings_set({"gitlab_url": "https://old.example", "gitlab_token": "secret"})
                config.settings_set({"gitlab_url": new_url})
                self.assertEqual(config.setting_str("gitlab_token"), "")

    def test_explicit_new_secret_is_preserved_on_host_change(self):
        config.settings_set({"gitlab_url": "https://old.example", "gitlab_token": "old"})
        config.settings_set({"gitlab_url": "https://new.example", "gitlab_token": "new"})
        self.assertEqual(config.setting_str("gitlab_token"), "new")
