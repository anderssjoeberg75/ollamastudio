"""Harness target directories must stay within configured roots."""
import io
import json
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from studio.harness.engine import VulnerabilityHarnessRunner
from studio.web.server import Handler


class HarnessTargetBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.workspace = os.path.join(self.tmp.name, "workspace")
        self.outside = os.path.join(self.tmp.name, "outside")
        os.mkdir(self.workspace)
        os.mkdir(self.outside)
        self.link = os.path.join(self.workspace, "escape")
        os.symlink(self.outside, self.link)
        for name, value in (("studio.config.code_workspace_root", self.workspace),
                            ("studio.codex.github.code_repos_root", None)):
            patcher = patch(name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def post(self, target):
        body = json.dumps({"target_dir": target, "create_issues": False, "send_email": False}).encode()
        handler = object.__new__(Handler)
        handler.path = "/api/harness/start"
        handler.headers = {"Content-Length": str(len(body))}
        handler.rfile = io.BytesIO(body)
        handler._host_ok = MagicMock(return_value=True)
        handler._auth_ok = MagicMock(return_value=True)
        handler._csrf_ok = MagicMock(return_value=True)
        handler._send_json = MagicMock()
        with patch("studio.harness.start_vulnerability_harness", return_value="run") as start:
            handler.do_POST()
        return handler._send_json, start

    def test_route_rejects_outside_and_symlink(self):
        for path in (self.outside, self.link):
            with self.subTest(path=path):
                response, start = self.post(path)
                self.assertEqual(response.call_args.args[1], 400)
                start.assert_not_called()

    def test_route_accepts_workspace_subdirectory(self):
        sub = os.path.join(self.workspace, "sub")
        os.mkdir(sub)
        response, start = self.post(sub)
        self.assertTrue(response.call_args.args[0]["ok"])
        self.assertEqual(start.call_args.kwargs["target_dir"], os.path.realpath(sub))

    def test_sibling_prefix_does_not_count_as_inside(self):
        sibling = self.workspace + "-other"
        os.mkdir(sibling)
        response, start = self.post(sibling)
        self.assertEqual(response.call_args.args[1], 400)
        start.assert_not_called()

    def test_configured_repository_root_is_allowed(self):
        with patch("studio.codex.github.code_repos_root", return_value=self.outside):
            response, start = self.post(self.outside)
        self.assertTrue(response.call_args.args[0]["ok"])
        self.assertEqual(start.call_args.kwargs["target_dir"], os.path.realpath(self.outside))

    def test_direct_runner_rejects_outside_target(self):
        with self.assertRaises(ValueError):
            VulnerabilityHarnessRunner("test", "local", target_dir=self.outside)

    def test_pentest_report_directory_does_not_use_workspace(self):
        runner = VulnerabilityHarnessRunner("test", "local", pentest_only=True)
        report_dir = runner._pentest_workspace()
        self.addCleanup(__import__("shutil").rmtree, report_dir, ignore_errors=True)
        self.assertNotEqual(os.path.realpath(report_dir), os.path.realpath(self.workspace))
