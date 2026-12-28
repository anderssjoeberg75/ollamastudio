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
                                ("_execute_vdh_hunting", []), ("_execute_vvs_validation", ([], []))):
                stack.enter_context(patch.object(runner, name, return_value=value))
            report = stack.enter_context(patch.object(runner, "_finalize_reporting"))
            runner.run()
            report.assert_called_once_with(root)

    @patch("studio.harness.engine._llm_chat")
    def test_string_confidence_and_null_severity_do_not_crash_artifacts_or_issues(self, chat):
        """Issue #224: konfidens som sträng och severity=None får inte krascha rapporter eller issue-skapande."""
        import tempfile
        chat.return_value = (
            '{"verdict":"confirmed","calculated_confidence":"0.88",'
            '"direct_entrypoint":0.9,"no_sanitization_found":0.9,'
            '"exploitation_feasibility":0.9,"poc":"curl /x"}', 10
        )
        with tempfile.TemporaryDirectory() as tmp:
            from studio import config
            old_db = config.DB_PATH
            config.DB_PATH = os.path.join(tmp, "h.db")
            try:
                runner = VulnerabilityHarnessRunner(run_id="mal-224", project="owner/repo", use_skills=False)
                cands = [{"id": "CAND-1", "title": "SQLi", "severity": None, "file": "a.py", "line": 5,
                          "problem": "sql injection", "attack_vector": "web", "fix": "params"}]
                confirmed, rejected = runner._execute_vvs_validation(tmp, cands)
                self.assertEqual(len(confirmed), 1, f"rejected={rejected}")
                runner.confirmed = confirmed
                runner._save_artifacts(tmp)
                from studio.harness.artifacts import artifact_dir
                self.assertTrue(os.path.isfile(os.path.join(artifact_dir(tmp, create=False), "REPORT.md")))

                created = []
                with patch("studio.harness.engine.setting_str", return_value="ghp-tok"), \
                     patch("studio.codex.github.github_list_issues", return_value=[]), \
                     patch("studio.codex.github.github_create_issue",
                           side_effect=lambda title, description="", labels=None, project_slug=None:
                           created.append((title, labels)) or (True, "url")):
                    runner._create_github_issues()
                self.assertEqual(len(created), 1)
                self.assertTrue(all(isinstance(l, str) for l in created[0][1]))
            finally:
                config.DB_PATH = old_db

    def test_infinity_line_in_vdh_findings_does_not_raise_overflow(self):
        """Issue #224: line=1e999 (float inf) från LLM får inte ge OverflowError i _same_finding/_hunt."""
        from studio.harness.engine import _same_finding
        a = {"title": "SQLi in login", "cwe": "CWE-89", "line": float("inf")}
        b = {"title": "XSS in profile", "cwe": "CWE-79", "line": 12}
        self.assertFalse(_same_finding(a, b))

        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "app.py"), "w", encoding="utf-8") as f:
                f.write("x = 1\n")
            runner = VulnerabilityHarnessRunner(run_id="inf-line", project="local",
                                                profile="quick", use_skills=False)
            units = [{"unit_id": "U1", "path": "app.py", "attack_class": "Injection"}]
            resp = (
                '[{"title": "SQL injection in login", "problem": "p1", "cwe": "CWE-89", "line": 1e999}, '
                '{"title": "Cross-site scripting in profile", "problem": "p2", "cwe": "CWE-79", "line": 2}]'
            )
            with patch("studio.harness.engine._llm_chat", return_value=(resp, 5)):
                cands = runner._execute_vdh_hunting(tmp, units)
            self.assertEqual(len(cands), 2)
            self.assertEqual(cands[0]["line"], 0)
