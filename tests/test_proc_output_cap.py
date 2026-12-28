"""Begränsad buffring av stdout/stderr i run_killable och run_in_sandbox (Issue #222)."""
import os
import stat
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from studio.codex import proc, sandbox


class ProcOutputCapTests(unittest.TestCase):
    def test_stdout_is_capped_and_flagged_truncated(self):
        cap = 64 * 1024
        res = proc.run_killable(
            [sys.executable, "-c", "import sys\nfor _ in range(40): sys.stdout.write('A' * 65536)"],
            timeout=30,
            output_cap=cap,
        )
        self.assertTrue(getattr(res, "truncated", False))
        self.assertLessEqual(len(res.stdout), cap + 256)

    def test_stderr_is_capped_and_flagged_truncated(self):
        cap = 64 * 1024
        res = proc.run_killable(
            [sys.executable, "-c", "import sys\nfor _ in range(40): sys.stderr.write('E' * 65536)"],
            timeout=30,
            output_cap=cap,
        )
        self.assertTrue(getattr(res, "truncated", False))
        self.assertLessEqual(len(res.stderr), cap + 256)

    def test_infinite_writer_is_killed_quickly_when_cap_exceeded(self):
        cap = 32 * 1024
        t0 = time.monotonic()
        res = proc.run_killable(
            [sys.executable, "-c", "while True: print('x' * 1000, flush=True)"],
            timeout=30,
            output_cap=cap,
        )
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 8.0)
        self.assertTrue(getattr(res, "truncated", False))
        self.assertLessEqual(len(res.stdout), cap + 256)

    def test_run_in_sandbox_caps_flood_and_removes_container(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = os.path.join(tmp, "ws")
            os.makedirs(ws)
            rm_log = os.path.join(tmp, "rm.log")
            bin_dir = os.path.join(tmp, "bin")
            os.makedirs(bin_dir)

            if os.name == "nt":
                py_script = os.path.join(bin_dir, "fake_docker.py")
                with open(py_script, "w", encoding="utf-8") as f:
                    f.write(
                        "import sys\n"
                        "if len(sys.argv) > 1 and sys.argv[1] == 'rm':\n"
                        f"    open({rm_log!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
                        "    sys.exit(0)\n"
                        "while True:\n"
                        "    sys.stdout.write('Z' * 4096)\n"
                        "    sys.stdout.flush()\n"
                    )
                docker_cmd = os.path.join(bin_dir, "docker.cmd")
                with open(docker_cmd, "w", encoding="utf-8") as f:
                    f.write(f'@echo off\r\n"{sys.executable}" "{py_script}" %*\r\n')
            else:
                docker_sh = os.path.join(bin_dir, "docker")
                with open(docker_sh, "w", encoding="utf-8") as f:
                    f.write(
                        f"#!{sys.executable}\n"
                        "import sys\n"
                        "if len(sys.argv) > 1 and sys.argv[1] == 'rm':\n"
                        f"    open({rm_log!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
                        "    sys.exit(0)\n"
                        "while True:\n"
                        "    sys.stdout.write('Z' * 4096)\n"
                        "    sys.stdout.flush()\n"
                    )
                os.chmod(docker_sh, 0o755)

            old_path = os.environ.get("PATH", "")
            with patch.dict(os.environ, {"PATH": bin_dir + os.pathsep + old_path}), \
                 patch.object(sandbox, "docker_available", return_value=True):
                t0 = time.monotonic()
                ok, out = sandbox.run_in_sandbox(["flood"], ws, timeout=30, output_cap=4096, allowed_root=ws)
                elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 10.0)
            self.assertLessEqual(len(out), 4096 + 512)
            self.assertTrue(os.path.exists(rm_log), "docker rm -f måste anropas när containern kapas")
            with open(rm_log, encoding="utf-8") as f:
                self.assertIn("rm -f ostudio-", f.read())


if __name__ == "__main__":
    unittest.main()
