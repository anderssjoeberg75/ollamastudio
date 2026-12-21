"""Tester för testverifieringsmodulen i studio.codex.testing."""
import os
import sys
import tempfile
import unittest
from unittest.mock import patch, MagicMock
from studio.codex.testing import find_test_runner, run_project_tests


class TestProjectTesting(unittest.TestCase):
    def test_passing_suite_with_non_utf8_output(self):
        with tempfile.TemporaryDirectory() as root:
            with open(os.path.join(root, "test_output.py"), "w", encoding="utf-8") as f:
                f.write("import os, unittest\n"
                        "class TestOutput(unittest.TestCase):\n"
                        "    def test_output(self):\n"
                        "        os.write(1, b'ok\\xe9')\n")
            runner = ([sys.executable, "-m", "unittest"], "unittest")
            with patch("studio.codex.testing.find_test_runner", return_value=runner), \
                 patch("studio.codex.testing.code_run_enabled", return_value=True), \
                 patch("studio.codex.testing.sandbox_enabled", return_value=False):
                passed, summary, details = run_project_tests(root)
            self.assertTrue(passed, summary)
            self.assertIn("ok\ufffd", details)

    def test_disabled_execution_does_not_discover_or_run_commands(self):
        with patch("studio.codex.testing.code_run_enabled", return_value=False, create=True), \
             patch("studio.codex.testing.find_test_runner") as find, \
             patch("studio.codex.testing.run_killable") as run:
            passed, summary, _ = run_project_tests("/dummy/project")
        self.assertIsNone(passed)
        find.assert_not_called()
        run.assert_not_called()

    def test_missing_test_runner_is_not_reported_as_pass(self):
        with patch("studio.codex.testing.code_run_enabled", return_value=True, create=True), \
             patch("studio.codex.testing.find_test_runner", return_value=(None, "no runner")):
            passed, _, _ = run_project_tests("/dummy/project")
        self.assertIsNone(passed)

    def test_sandbox_enabled_never_runs_tests_on_host(self):
        with patch("studio.codex.testing.code_run_enabled", return_value=True, create=True), \
             patch("studio.codex.testing.sandbox_enabled", return_value=True, create=True), \
             patch("studio.codex.testing.find_test_runner", return_value=(["python3", "-m", "pytest", "-q"], "python_pytest")), \
             patch("studio.codex.testing.run_in_sandbox", return_value=(False, "Docker unavailable"), create=True) as sandbox, \
             patch("studio.codex.testing.run_killable") as run:
            passed, summary, _ = run_project_tests("/dummy/project")
        self.assertFalse(passed)
        self.assertIn("Docker unavailable", summary)
        sandbox.assert_called_once()
        run.assert_not_called()

    def test_repository_pytest_executable_is_not_selected(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, ".venv", "bin"))
            local_runner = os.path.join(root, ".venv", "bin", "pytest")
            with open(local_runner, "w") as f:
                f.write("#!/bin/sh\nexit 0\n")
            os.chmod(local_runner, 0o755)
            with open(os.path.join(root, "pytest.ini"), "w") as f:
                f.write("[pytest]\n")
            cmd, _ = find_test_runner(root)
        self.assertEqual(cmd, ["python3", "-m", "pytest", "-q"])

    def test_host_path_excludes_workspace_and_relative_entries(self):
        with tempfile.TemporaryDirectory() as root:
            repo_bin = os.path.join(root, ".venv", "bin")
            with patch("studio.codex.testing.code_run_enabled", return_value=True), \
                 patch("studio.codex.testing.sandbox_enabled", return_value=False), \
                 patch("studio.codex.testing.find_test_runner", return_value=(["python3", "-m", "pytest"], "python_pytest")), \
                 patch("studio.codex.testing.safe_env", return_value={"PATH": os.pathsep.join([repo_bin, ".", "/usr/bin"])}), \
                 patch("studio.codex.testing.run_killable", return_value=MagicMock(returncode=0, stdout="ok", stderr="")) as run:
                run_project_tests(root)
            self.assertEqual(run.call_args.kwargs["env"]["PATH"], "/usr/bin")

    def test_empty_safe_path_does_not_execute_from_workspace(self):
        with tempfile.TemporaryDirectory() as root:
            with patch("studio.codex.testing.code_run_enabled", return_value=True), \
                 patch("studio.codex.testing.sandbox_enabled", return_value=False), \
                 patch("studio.codex.testing.find_test_runner", return_value=(["python3", "-m", "pytest"], "python_pytest")), \
                 patch("studio.codex.testing.safe_env", return_value={"PATH": "."}), \
                 patch("studio.codex.testing.run_killable") as run:
                passed, _, _ = run_project_tests(root)
            self.assertFalse(passed)
            run.assert_not_called()

    def test_find_test_runner_no_workspace(self):
        cmd, runner = find_test_runner("/path/that/does/not/exist")
        self.assertIsNone(cmd)

    @patch("os.path.isdir", return_value=True)
    @patch("os.path.exists")
    def test_find_test_runner_pytest(self, mock_exists, mock_isdir):
        def exists_side_effect(path):
            if "pyproject.toml" in path or "pytest" in path:
                return True
            return False
        mock_exists.side_effect = exists_side_effect

        cmd, runner = find_test_runner("/dummy/project")
        self.assertIsNotNone(cmd)
        self.assertEqual(runner, "python_pytest")

    @patch("studio.codex.testing.code_run_enabled", return_value=True)
    @patch("studio.codex.testing.sandbox_enabled", return_value=False)
    @patch("studio.codex.testing.find_test_runner", return_value=(["pytest", "-q"], "python_pytest"))
    @patch("studio.codex.testing.run_killable")
    def test_run_project_tests_success(self, mock_sub, mock_find, mock_sandbox, mock_enabled):
        mock_sub.return_value = MagicMock(returncode=0, stdout="312 passed in 12s", stderr="")
        passed, summary, details = run_project_tests("/dummy/project")
        self.assertTrue(passed)
        self.assertIn("312 passed", summary)

    @patch("studio.codex.testing.code_run_enabled", return_value=True)
    @patch("studio.codex.testing.sandbox_enabled", return_value=False)
    @patch("studio.codex.testing.find_test_runner", return_value=(["pytest", "-q"], "python_pytest"))
    @patch("studio.codex.testing.run_killable")
    def test_run_project_tests_failure(self, mock_sub, mock_find, mock_sandbox, mock_enabled):
        mock_sub.return_value = MagicMock(returncode=1, stdout="1 failed, 311 passed in 12s", stderr="")
        passed, summary, details = run_project_tests("/dummy/project")
        self.assertFalse(passed)
        self.assertIn("1 failed", summary)


if __name__ == "__main__":
    unittest.main()
