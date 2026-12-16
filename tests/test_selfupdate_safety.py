"""Självuppdateringen får inte radera lokala ändringar, tolka språk eller köras parallellt (Issue #141)."""
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

import studio.config as cfg
from studio import selfupdate


def g(cwd, *a):
    return subprocess.run(["git"] + list(a), cwd=cwd, capture_output=True, text=True)


@unittest.skipUnless(shutil.which("git"), "git saknas")
class SelfUpdateSafetyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.remote = os.path.join(self.tmp, "remote.git")
        self.work = os.path.join(self.tmp, "work")
        self.app = os.path.join(self.tmp, "app")
        g(self.tmp, "init", "--bare", "-b", "main", self.remote)
        g(self.tmp, "clone", self.remote, self.work)
        for k, v in (("user.email", "t@t.invalid"), ("user.name", "T")):
            g(self.work, "config", k, v)
        g(self.work, "checkout", "-B", "main")
        self._commit("ollama_web.py", "x = 1\n")
        self._commit("local.txt", "original\n")
        g(self.work, "push", "-u", "origin", "main")
        g(self.tmp, "clone", self.remote, self.app)
        old = cfg.APP_DIR
        cfg.APP_DIR = self.app
        self.addCleanup(setattr, cfg, "APP_DIR", old)

    def _commit(self, name, text):
        with open(os.path.join(self.work, name), "w") as f:
            f.write(text)
        g(self.work, "add", "-A")
        g(self.work, "commit", "-m", "c")

    def _head(self):
        return g(self.app, "rev-parse", "HEAD").stdout.strip()

    def test_dirty_tracked_file_survives_and_update_refused(self):
        self._commit("ollama_web.py", "this is not python(\n")
        g(self.work, "push")
        local = os.path.join(self.app, "local.txt")
        with open(local, "w") as f:
            f.write("x = 'local edit'\n")
        before = self._head()
        r = selfupdate.self_update()
        self.assertFalse(r["ok"])
        self.assertFalse(r["restart"])
        with open(local) as f:
            self.assertEqual(f.read(), "x = 'local edit'\n")
        self.assertEqual(self._head(), before)

    def test_broken_upstream_is_rolled_back_with_keep(self):
        before = self._head()
        self._commit("ollama_web.py", "this is not python(\n")
        g(self.work, "push")
        r = selfupdate.self_update()
        self.assertFalse(r["ok"])
        self.assertEqual(self._head(), before)

    def _broken_check(self, exc):
        import sys
        real = subprocess.run

        def run(cmd, *a, **k):
            if cmd and cmd[0] == sys.executable:
                raise exc
            return real(cmd, *a, **k)
        return run

    def test_import_check_timeout_or_error_rolls_back(self):
        import sys
        for exc in (subprocess.TimeoutExpired([sys.executable], 60), OSError("no python")):
            with self.subTest(exc=type(exc).__name__):
                before = self._head()
                self._commit("ollama_web.py", "x = %d\n" % id(exc))
                g(self.work, "push")
                with patch.object(selfupdate.subprocess, "run", side_effect=self._broken_check(exc)):
                    r = selfupdate.self_update()
                self.assertFalse(r["ok"])
                self.assertFalse(r["restart"])
                self.assertEqual(self._head(), before)
                g(self.app, "fetch", "-q")

    def test_unknown_head_refuses_to_pull(self):
        before = self._head()
        self._commit("ollama_web.py", "x = 99\n")
        g(self.work, "push")
        with patch.object(selfupdate, "_head", return_value=""):
            r = selfupdate.self_update()
        self.assertFalse(r["ok"])
        self.assertEqual(self._head(), before)

    def test_same_sha_means_no_restart_regardless_of_locale(self):
        with patch.dict(os.environ, {"LC_ALL": "sv_SE.UTF-8", "LANG": "sv_SE.UTF-8"}):
            r = selfupdate.self_update()
        self.assertTrue(r["ok"], r["output"])
        self.assertFalse(r["restart"])

    def test_concurrent_update_is_refused(self):
        self.assertTrue(selfupdate._update_lock.acquire(blocking=False))
        try:
            r = selfupdate.self_update()
        finally:
            selfupdate._update_lock.release()
        self.assertFalse(r["ok"])
        self.assertIn("pågår redan", r["output"])


if __name__ == "__main__":
    unittest.main()
