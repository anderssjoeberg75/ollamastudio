"""Malformed model fields must not abort validation of other candidates."""
import os
import unittest
from unittest.mock import patch

from studio.harness.validation_gate import check_never_submit, evaluate_7question_gate
from studio.harness.chain_builder import build_exploit_chains
from studio.harness.engine import VulnerabilityHarnessRunner


class MalformedCandidateTests(unittest.TestCase):
    def test_non_string_poc_is_handled(self):
        for poc in (None, ["curl x"]):
            with self.subTest(poc=poc):
                check_never_submit({"title": "No rate limiting", "poc": poc})
                evaluate_7question_gate({"title": "Rate limiting", "poc": poc})

    def test_dict_framework_references_are_deduplicated(self):
        ref = {"framework": "OWASP", "control": "A01"}
        findings = [
            {"id": "a", "title": "Open redirect", "file": "a", "framework_refs": [ref]},
            {"id": "b", "title": "OAuth token leak", "file": "b", "framework_refs": [dict(ref)]},
        ]
        chains = build_exploit_chains(findings)
        self.assertEqual(len(chains), 1)
        self.assertEqual(chains[0]["framework_refs"], [ref])

    @patch("studio.harness.engine._llm_chat")
    def test_bad_candidate_does_not_abort_other_candidates(self, chat):
        chat.return_value = ('{"verdict":"rejected","calculated_confidence":0.1}', 1)
        runner = VulnerabilityHarnessRunner(run_id="malformed", project="test/proj")
        candidates = [{"title": "No rate limiting", "poc": None, "file": ""},
                      {"title": "Broken field", "file": []},
                      {"title": "Next candidate", "file": ""}]
        confirmed, rejected = runner._execute_vvs_validation(".", candidates)
        self.assertEqual(confirmed, [])
        self.assertEqual(len(rejected), 3)
        self.assertIn("validation", rejected[1]["rejection_reason"].lower())
        self.assertEqual(rejected[2]["title"], "Next candidate")

    def test_chain_failure_still_reaches_reporting(self):
        import tempfile
        from contextlib import ExitStack

        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            root = os.path.realpath(tmp)
            # Harness targets must live inside a configured root.
            stack.enter_context(patch("studio.config.code_workspace_root", return_value=root))
            stack.enter_context(patch("studio.codex.github.code_repos_root", return_value=None))
            runner = VulnerabilityHarnessRunner(run_id="chain-error", project="local", target_dir=root,
                                                use_skills=False)
            stack.enter_context(patch("studio.harness.engine.sqlite3.connect"))
            stack.enter_context(patch("studio.harness.brain.SecurityBrain"))
            stack.enter_context(patch("studio.harness.chain_builder.build_exploit_chains",
                                      side_effect=ValueError("bad reference")))
            for name, value in (("_sync_db", None), ("_collect_source_files", []),
                                ("_run_multiscanner_suite", []), ("_build_coverage_ledger", []),
                                ("_execute_vdh_hunting", []), ("_execute_vvs_validation", ([], [])),
                                ("_run_pentest_phase", None)):
                stack.enter_context(patch.object(runner, name, return_value=value))
            report = stack.enter_context(patch.object(runner, "_finalize_reporting"))
            runner.run()
            report.assert_called_once_with(root)
