"""En timeout ska döda hela processträdet, inte bara det direkta barnet (Issue #199)."""
import os
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from studio.codex import commands, proc, testing


def _gone(pid, wait=3.0):
    end = time.time() + wait
    while time.time() < end:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        try:                       # zombie som redan dött men inte reapats av init räknas som borta
            with open("/proc/%d/stat" % pid) as f:
                if f.read().split()[2] == "Z":
                    return True
        except OSError:
            return True
        time.sleep(0.1)
    return False


SPAWNER = """
import subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
open(sys.argv[1], "w").write(str(child.pid))
time.sleep(300)
"""


@unittest.skipUnless(os.name == "posix", "process groups are POSIX-only here")
class ProcessGroupKillTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.pidfile = os.path.join(self.tmp, "child.pid")
        self.script = os.path.join(self.tmp, "spawn.py")
        with open(self.script, "w") as f:
            f.write(SPAWNER)

    def _child_pid(self):
        with open(self.pidfile) as f:
            return int(f.read())

    def test_run_killable_kills_grandchildren(self):
        with self.assertRaises(proc.subprocess.TimeoutExpired):
            proc.run_killable([sys.executable, self.script, self.pidfile], timeout=2)
        self.assertTrue(_gone(self._child_pid()))

    def test_run_killable_decodes_output_without_losing_exit_status(self):
        cmd = [sys.executable, "-c", r"import os; os.write(1, b'ok\xe9'); os.write(2, b'\xff!'); raise SystemExit(7)"]
        result = proc.run_killable(cmd, timeout=10)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (7, "ok\ufffd", "\ufffd!"))

    def test_run_killable_preserves_binary_output(self):
        cmd = [sys.executable, "-c", r"import os; os.write(1, b'ok\xe9')"]
        result = proc.run_killable(cmd, timeout=10, text=False)
        self.assertEqual(result.stdout, b"ok\xe9")

    def test_run_killable_returns_completed_process(self):
        p = proc.run_killable([sys.executable, "-c", "print('hi')"], timeout=10)
        self.assertEqual((p.returncode, p.stdout.strip()), (0, "hi"))

    def test_project_tests_timeout_kills_tree(self):
        with patch.object(testing, "find_test_runner", return_value=([sys.executable, self.script, self.pidfile], "x")), \
             patch.object(testing, "code_run_enabled", return_value=True), \
             patch.object(testing, "sandbox_enabled", return_value=False):
            passed, summary, _ = testing.run_project_tests(root=self.tmp, timeout=2)
        self.assertFalse(passed)
        self.assertIn("timeout", summary)
        self.assertTrue(_gone(self._child_pid()))

    def test_agent_command_timeout_kills_tree(self):
        with patch.object(commands, "code_workspace_root", return_value=self.tmp), \
             patch.object(commands, "code_run_enabled", return_value=True), \
             patch.object(commands, "code_run_timeout", return_value=2), \
             patch("studio.codex.sandbox.sandbox_enabled", return_value=False):
            ok, out = commands.run_command("%s %s %s" % (sys.executable, self.script, self.pidfile), force=True)
        self.assertFalse(ok)
        self.assertIn("timeout", out)
        self.assertTrue(_gone(self._child_pid()))


if __name__ == "__main__":
    unittest.main()
