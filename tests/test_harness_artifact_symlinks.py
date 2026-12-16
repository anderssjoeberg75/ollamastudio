"""Harnessen får aldrig skriva artefakter i det granskade (opålitliga) trädet (Issue #185)."""
import os
import tempfile
import unittest
from unittest.mock import patch

import studio.config as config
from studio.harness.artifacts import artifact_dir
from studio.harness.brain import SecurityBrain
from studio.harness.engine import VulnerabilityHarnessRunner


class ArtifactLocationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.repo = os.path.join(self.tmp, "repo")
        self.outside = os.path.join(self.tmp, "home")
        os.makedirs(self.repo)
        os.makedirs(self.outside)
        self.orig = config.DB_PATH
        config.DB_PATH = os.path.join(self.tmp, "app", "studio.db")
        os.makedirs(os.path.dirname(config.DB_PATH))
        self.addCleanup(setattr, config, "DB_PATH", self.orig)

    def test_artifact_dir_is_outside_the_repo_and_stable(self):
        d = artifact_dir(self.repo)
        self.assertFalse(os.path.realpath(d).startswith(os.path.realpath(self.repo) + os.sep))
        self.assertEqual(d, artifact_dir(self.repo))
        self.assertNotEqual(d, artifact_dir(self.outside))
        self.assertEqual(os.stat(d).st_mode & 0o777, 0o700)

    def test_symlinked_harness_dir_in_repo_is_never_written(self):
        os.symlink(self.outside, os.path.join(self.repo, ".vulnerability-harness"))
        brain = SecurityBrain(self.repo)
        brain.record_tested_file("auth$(touch PWNED).py", 1)
        brain.record_outcome(["a"], ["b"])
        runner = VulnerabilityHarnessRunner(run_id="s", project="local", use_skills=False)
        runner.confirmed = [{"id": "a", "title": "t", "severity": "high", "file": "a.py"}]
        with patch.object(runner, "_log"):
            runner._save_artifacts(self.repo) if hasattr(runner, "_save_artifacts") else runner._finalize_reporting(self.repo)
        self.assertEqual(os.listdir(self.outside), [])
        self.assertTrue(os.path.isfile(os.path.join(artifact_dir(self.repo), "journal.jsonl")))

    def test_symlinked_journal_file_untouched(self):
        target = os.path.join(self.outside, ".bashrc")
        with open(target, "w") as f:
            f.write("original\n")
        os.makedirs(os.path.join(self.repo, ".vulnerability-harness"))
        os.symlink(target, os.path.join(self.repo, ".vulnerability-harness", "journal.jsonl"))
        SecurityBrain(self.repo).record_tested_file("x.py", 1)
        with open(target) as f:
            self.assertEqual(f.read(), "original\n")

    def test_regular_file_named_like_harness_dir_does_not_crash(self):
        with open(os.path.join(self.repo, ".vulnerability-harness"), "w") as f:
            f.write("x")
        SecurityBrain(self.repo).record_tested_file("a.py", 1)


if __name__ == "__main__":
    unittest.main()
