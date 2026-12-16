"""Allowlisted commands must not accept arbitrary flags or outside paths (#123)."""
import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

from studio.codex import commands

DEFAULT_ALLOWLIST = ["pytest", "python -m pytest", "python -m unittest", "ruff", "flake8",
                     "npm test", "npm run lint", "go test", "cargo test", "make test"]

BYPASSES = [
    "pytest --basetemp=/tmp/victim",
    "pytest --junitxml=/tmp/out.xml",
    "pytest --override-ini=addopts=-pevil",
    "pytest --config-file=/tmp/evil.ini",
    "pytest -pmodule",
    "python -m pytest --basetemp /tmp/victim",
    "make test -fevil.mk",
    "make test --fil=evil.mk",
    "make test -C/other",
    "make test SHELL=/bin/sh",
    "go test --exec=/bin/sh",
    "go test --toolexec=/bin/x",
    "go test -exec /bin/sh",
    "flake8 --output-file=/root/.bashrc",
    "ruff check --output-file /root/.bashrc",
    "ruff check --fix /etc",
    "cargo test --config target.x.runner=/bin/x",
    "pytest /etc/passwd",
    "pytest ../outside",
    "python -m unittest discover -s /etc",
    "npm test --script-shell=/bin/sh",
    # Issue #189: positionella argument per verktyg
    "make test deploy",
    "make test install clean",
    "pytest @args.txt",
    "python -m pytest @a",
    "ruff format",
    "ruff clean",
    "go test example.com/x/y",
    "pytest not_a_real_path.py",
    "python -m unittest antigravity",
    "npm test -- --watch",
    "cargo test $(id)",
]


class CodeRunAllowlistBypassTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        # Positionella sökvägar måste finnas i arbetsytan (Issue #189).
        for d in ("tests", "src", "pkg"):
            os.makedirs(os.path.join(self.root, d))
        for f in ("tests/test_a.py", "tests/__init__.py", "src/app.py", "pkg/x_test.go"):
            open(os.path.join(self.root, f), "w").close()
        for name, value in (("code_run_allowlist", DEFAULT_ALLOWLIST), ("code_workspace_root", self.root)):
            p = patch.object(commands, name, return_value=value)
            p.start()
            self.addCleanup(p.stop)

    def test_bypasses_are_not_auto_allowed(self):
        for cmd in BYPASSES:
            with self.subTest(cmd=cmd):
                self.assertFalse(commands.code_run_allowed(cmd))

    def test_normal_use_is_still_allowed(self):
        for cmd in ("pytest", "pytest -q tests/", "pytest -x -k 'login and not slow' tests/test_a.py::T::t",
                    "python -m pytest -v", "python -m unittest discover -s tests -p 'test_*.py'",
                    "python -m unittest -v", "ruff check .", "ruff check --fix src", "flake8 src",
                    "npm test", "npm run lint", "go test ./...", "go test -run TestX -count=1 ./pkg",
                    "cargo test --release", "make test",
                    "python -m unittest tests.test_a", "cargo test my_mod::it_works"):
            with self.subTest(cmd=cmd):
                self.assertTrue(commands.code_run_allowed(cmd))

    def test_subcommand_in_allowlist_entry_counts(self):
        with patch.object(commands, "code_run_allowlist", return_value=["ruff check"]):
            self.assertTrue(commands.code_run_allowed("ruff check src"))
            self.assertFalse(commands.code_run_allowed("ruff check format"))

    def test_explicit_wildcard_entry_allows_any_arguments(self):
        with patch.object(commands, "code_run_allowlist", return_value=["pytest *"]):
            self.assertTrue(commands.code_run_allowed("pytest --basetemp=x"))
            self.assertFalse(commands.code_run_allowed("pytest; rm x"))
            self.assertFalse(commands.code_run_allowed("ruff check"))


if __name__ == "__main__":
    unittest.main()
