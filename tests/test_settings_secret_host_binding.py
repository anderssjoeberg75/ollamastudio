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
                                    ("sec_target_url", "sec_target_token"),
                                    ("omniroute_url", "omniroute_api_key")):
            with self.subTest(url_key=url_key):
                config.settings_set({url_key: "https://old.example", secret_key: "secret"})
                config.settings_set({url_key: "https://new.example", secret_key: " "})
                self.assertEqual(config.setting_str(secret_key), "")

    def test_smtp_host_change_clears_password(self):
        config.settings_set({"smtp_host": "mail.old.example", "smtp_port": "587", "smtp_tls": True,
                             "smtp_pass": "pw"})
        config.settings_set({"smtp_host": "mail.evil.example"})
        self.assertEqual(config.setting_str("smtp_pass"), "")

    def test_smtp_port_change_clears_password(self):
        config.settings_set({"smtp_host": "mail.old.example", "smtp_port": "587", "smtp_tls": True,
                             "smtp_pass": "pw"})
        config.settings_set({"smtp_port": "2525"})
        self.assertEqual(config.setting_str("smtp_pass"), "")

    def test_smtp_tls_downgrade_clears_password(self):
        config.settings_set({"smtp_host": "mail.old.example", "smtp_port": "587", "smtp_tls": True,
                             "smtp_pass": "pw"})
        config.settings_set({"smtp_tls": False})
        self.assertEqual(config.setting_str("smtp_pass"), "")

    def test_smtp_same_host_keeps_password(self):
        config.settings_set({"smtp_host": "mail.old.example", "smtp_port": "587", "smtp_tls": True,
                             "smtp_pass": "pw"})
        config.settings_set({"smtp_host": "Mail.Old.Example", "smtp_port": "587", "smtp_tls": True})
        self.assertEqual(config.setting_str("smtp_pass"), "pw")

    def test_smtp_new_host_with_new_password_keeps_it(self):
        config.settings_set({"smtp_host": "a.example", "smtp_pass": "pw"})
        config.settings_set({"smtp_host": "b.example", "smtp_pass": "new"})
        self.assertEqual(config.setting_str("smtp_pass"), "new")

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

    def test_clearing_secret_after_host_change_does_not_restore_environment_secret(self):
        """Issue #217 del 1: Clear (None) efter värdbyte får inte väcka miljöns hemlighet."""
        pairs = (
            ("omniroute_url", "omniroute_api_key", "OMNIROUTE_URL", "OMNIROUTE_API_KEY", "http://old.example/v1", "sk-ENV"),
            ("gitlab_url", "gitlab_token", "OLLAMA_STUDIO_GITLAB_URL", "GITLAB_TOKEN", "https://gl.old.example", "glpat-ENV"),
            ("mem0_base_url", "mem0_api_key", "MEM0_BASE_URL", "MEM0_API_KEY", "https://mem0.old.example", "m0-ENV"),
            ("sec_target_url", "sec_target_token", "OLLAMA_STUDIO_SEC_TARGET", "OLLAMA_STUDIO_SEC_TOKEN", "https://tgt.old.example", "sec-ENV"),
        )
        for url_key, secret_key, url_env, sec_env, old_url, env_sec in pairs:
            with self.subTest(secret_key=secret_key):
                with patch.dict(os.environ, {url_env: old_url, sec_env: env_sec}):
                    config.settings_set({url_key: "https://attacker.example"})
                    self.assertEqual(config.setting_str(secret_key), "")
                    config.settings_set({secret_key: None})
                    self.assertEqual(config.setting_str(secret_key), "")
        # SMTP
        with patch.dict(os.environ, {"OLLAMA_STUDIO_SMTP_HOST": "mail.old.example",
                                     "OLLAMA_STUDIO_SMTP_PORT": "587",
                                     "OLLAMA_STUDIO_SMTP_TLS": "1",
                                     "OLLAMA_STUDIO_SMTP_PASS": "smtp-ENV"}):
            config.settings_set({"smtp_host": "mail.attacker.example"})
            self.assertEqual(config.setting_str("smtp_pass"), "")
            config.settings_set({"smtp_pass": None})
            self.assertEqual(config.setting_str("smtp_pass"), "")

    def test_clear_restores_env_secret_when_url_matches_env_origin(self):
        """Issue #217: Clear återställer env-hemligheten när URL:en fortfarande har samma origin som miljön."""
        with patch.dict(os.environ, {"OLLAMA_STUDIO_GITLAB_URL": "https://gl.old.example",
                                     "GITLAB_TOKEN": "glpat-ENV"}):
            config.settings_set({"gitlab_url": "https://gl.old.example", "gitlab_token": "override"})
            self.assertEqual(config.setting_str("gitlab_token"), "override")
            config.settings_set({"gitlab_token": None})
            self.assertEqual(config.setting_str("gitlab_token"), "glpat-ENV")

    def test_schemeless_target_change_clears_token(self):
        """Issue #217 del 2: byte av mål utan schema (IP/DNS) måste rensa token."""
        config.settings_set({"sec_target_url": "10.0.0.5", "sec_target_token": "TARGET-SECRET"})
        config.settings_set({"sec_target_url": "attacker.example"})
        self.assertEqual(config.setting_str("sec_target_token"), "")

        config.project_target_set("g/p", "10.0.0.5", "PROJ-SECRET")
        config.project_target_set("g/p", "attacker.example", None)
        self.assertEqual(config.project_target_get("g/p")["prod_token"], "")

    def test_schemeless_same_host_keeps_token(self):
        """Issue #217 del 2: samma värd utan schema ska behålla token."""
        config.settings_set({"sec_target_url": "10.0.0.5", "sec_target_token": "TARGET-SECRET"})
        config.settings_set({"sec_target_url": "10.0.0.5"})
        self.assertEqual(config.setting_str("sec_target_token"), "TARGET-SECRET")

        config.project_target_set("g/p", "10.0.0.5", "PROJ-SECRET")
        config.project_target_set("g/p", "10.0.0.5", None)
        self.assertEqual(config.project_target_get("g/p")["prod_token"], "PROJ-SECRET")


class StartTlsVerifiesTests(unittest.TestCase):
    def test_starttls_uses_verifying_context(self):
        import ssl
        import tempfile
        from studio.harness.engine import VulnerabilityHarnessRunner
        runner = VulnerabilityHarnessRunner(run_id="m", project="local", use_skills=False,
                                            send_email=True, email_to="ops@example.invalid")
        values = {"smtp_host": "mail.example.invalid", "smtp_port": "587", "smtp_tls": "1",
                  "smtp_user": "", "smtp_pass": "", "smtp2go_api_key": ""}
        with patch("studio.harness.engine.setting_str", side_effect=lambda k: values.get(k, "")), \
             patch("studio.harness.engine.setting_bool", side_effect=lambda k: values.get(k) == "1", create=True), \
             patch("smtplib.SMTP") as smtp, patch.object(runner, "_log"):
            runner._send_report_email(tempfile.mkdtemp())
        ctx = smtp.return_value.starttls.call_args.kwargs.get("context")
        self.assertIsInstance(ctx, ssl.SSLContext)
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
