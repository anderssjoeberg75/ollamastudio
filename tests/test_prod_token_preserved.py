"""Projektets prod-token får aldrig raderas tyst (Issue #153)."""
import io
import json
import os
import tempfile
import unittest
from unittest.mock import MagicMock

import studio.config as config
from studio import scheduler
from studio.web.server import Handler


class ProdTokenPreservedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.orig_db = config.DB_PATH
        config.DB_PATH = os.path.join(self.tmp.name, "t.db")
        self.addCleanup(setattr, config, "DB_PATH", self.orig_db)
        config.init_db() if hasattr(config, "init_db") else None
        config.project_target_set("g/a", "https://p.example", "T", sec_mode="full")

    def test_empty_token_means_unchanged(self):
        config.project_target_set("g/a", "https://p.example/v2", "")
        self.assertEqual(config.project_target_get("g/a")["prod_token"], "T")

    def test_explicit_clear(self):
        config.project_target_set("g/a", "https://p.example", "", clear_token=True)
        self.assertEqual(config.project_target_get("g/a")["prod_token"], "")

    def test_schedule_save_keeps_project_token_and_mode(self):
        scheduler.schedule_save({"project": "g/a", "prod_server": "", "prod_token": "",
                                 "sec_mode": "safe", "interval_hours": 24})
        pt = config.project_target_get("g/a")
        self.assertEqual(pt["prod_token"], "T")
        self.assertEqual(pt["sec_mode"], "full")
        self.assertEqual(pt["prod_server"], "https://p.example")
        jobs = scheduler.schedules_list() if hasattr(scheduler, "schedules_list") else scheduler.schedule_list()
        job = jobs[0] if isinstance(jobs, list) else list(jobs.values())[0]
        self.assertTrue(job["has_prod_token"])

    def _post(self, body):
        raw = json.dumps(body).encode()
        h = object.__new__(Handler)
        h.path = "/api/gitlab/targets"
        h.headers = {"Content-Length": str(len(raw))}
        h.rfile = io.BytesIO(raw)
        h._host_ok = MagicMock(return_value=True)
        h._auth_ok = MagicMock(return_value=True)
        h._csrf_ok = MagicMock(return_value=True)
        h._send_json = MagicMock()
        h.do_POST()
        return h._send_json

    def test_route_changing_server_keeps_token(self):
        self._post({"project": "g/a", "prod_server": "https://p.example/x", "prod_token": ""})
        self.assertEqual(config.project_target_get("g/a")["prod_token"], "T")

    def test_route_delete(self):
        self._post({"project": "g/a", "delete": True})
        self.assertEqual(config.project_target_get("g/a")["prod_server"], "")
        self.assertEqual(config.project_target_get("g/a")["prod_token"], "")

    def test_route_clear_token(self):
        self._post({"project": "g/a", "prod_server": "https://p.example", "prod_token": "", "clear_token": True})
        self.assertEqual(config.project_target_get("g/a")["prod_token"], "")
        self.assertEqual(config.project_target_get("g/a")["prod_server"], "https://p.example")


if __name__ == "__main__":
    unittest.main()
