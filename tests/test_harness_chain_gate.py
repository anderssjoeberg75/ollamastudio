"""Kedjebyggare, Never-Submit och 7-frågegrinden ska ge rätt utfall (Issue #157)."""
import unittest
from unittest.mock import patch

from studio.harness.chain_builder import build_exploit_chains, classify_capability
from studio.harness.cvss_v31 import base_score
from studio.harness.validation_gate import check_never_submit, evaluate_7question_gate
from studio.harness.engine import VulnerabilityHarnessRunner, _apply_chains_and_deferred


class ClassificationTests(unittest.TestCase):
    def test_substrings_do_not_classify_as_rce(self):
        for cand in ({"title": "Unbounded page size", "cwe": "CWE-400 (Uncontrolled Resource Consumption)"},
                     {"title": "Weak hashing", "problem": "Source-to-sink: input reaches md5()"},
                     {"title": "User can force a large page size"},
                     {"title": "Root directory listing is cached", "problem": "llama tokenizer"}):
            with self.subTest(cand=cand):
                self.assertEqual(classify_capability(cand), "generic_defect")

    def test_cwe_ids_take_precedence(self):
        self.assertEqual(classify_capability({"title": "x", "cwe": "CWE-78"}), "rce")
        self.assertEqual(classify_capability({"title": "x", "cwe": "CWE-22 (Path Traversal)"}), "path_traversal")
        self.assertEqual(classify_capability({"title": "x", "cwe": "CWE-918"}), "ssrf")

    def test_traversal_plus_dos_is_no_chain(self):
        findings = [{"id": "a", "title": "Path traversal in download", "cwe": "CWE-22", "file": "a.py"},
                    {"id": "b", "title": "Unbounded page size", "cwe": "CWE-400 (Uncontrolled Resource Consumption)", "file": "b.py"},
                    {"id": "c", "title": "Weak hashing", "problem": "Source-to-sink", "file": "c.py"}]
        self.assertEqual(build_exploit_chains(findings), [])

    def test_one_chain_per_source_and_consistent_cvss(self):
        findings = [{"id": "a", "title": "Path traversal in download", "cwe": "CWE-22", "file": "a.py"},
                    {"id": "b", "title": "Hardcoded API key exposed", "cwe": "CWE-798", "file": "b.py"},
                    {"id": "c", "title": "Leaked password in config", "file": "c.py"}]
        chains = build_exploit_chains(findings)
        self.assertEqual(len(chains), 1)
        cv = chains[0]["cvss"]
        self.assertEqual(cv["score"], base_score(cv["vector"])["score"])
        self.assertEqual(cv["severity"], chains[0]["severity"])

    def test_distinct_chains_get_distinct_titles_and_both_create_issues(self):
        """Issue #264: två kedjor av samma regel i olika filpar måste få skilda titlar."""
        findings = [
            {"id": "CAND-1", "title": "Path traversal in a", "cwe": "CWE-22", "file": "a1.py",
             "vvs_validation": {"calculated_confidence": 0.61}},
            {"id": "CAND-2", "title": "Hardcoded API key in b", "cwe": "CWE-798", "file": "b1.py",
             "vvs_validation": {"calculated_confidence": 0.62}},
            {"id": "CAND-3", "title": "Path traversal in c", "cwe": "CWE-22", "file": "a2.py",
             "vvs_validation": {"calculated_confidence": 0.70}},
            {"id": "CAND-4", "title": "Hardcoded API key in d", "cwe": "CWE-798", "file": "b2.py",
             "vvs_validation": {"calculated_confidence": 0.80}},
        ]
        chains = build_exploit_chains(findings)
        self.assertEqual(len(chains), 2)
        self.assertNotEqual(chains[0]["title"], chains[1]["title"])
        self.assertIn("a1.py", chains[0]["title"])
        self.assertIn("b1.py", chains[0]["title"])

        runner = VulnerabilityHarnessRunner("vh-ch", "owner/repo", provider="github")
        runner.confirmed = chains
        created = []
        with patch("studio.harness.engine.setting_str", return_value="ghp-tok"), \
             patch("studio.codex.github.github_list_issues", return_value=[]), \
             patch("studio.codex.github.github_create_issue",
                   side_effect=lambda title, **kw: created.append(title) or (True, "url")):
            runner._create_github_issues()
        self.assertEqual(len(created), 2)

    def test_chain_confidence_is_min_of_links(self):
        """Issue #264: kedjans konfidens ska vara lägsta länkens, inte 0.90."""
        findings = [
            {"id": "CAND-1", "title": "Path traversal", "cwe": "CWE-22", "file": "a.py",
             "vvs_validation": {"calculated_confidence": 0.61}},
            {"id": "CAND-2", "title": "Hardcoded API key", "cwe": "CWE-798", "file": "b.py",
             "vvs_validation": {"calculated_confidence": 0.62}},
        ]
        chains = build_exploit_chains(findings)
        self.assertEqual(len(chains), 1)
        self.assertAlmostEqual(chains[0]["vvs_validation"]["calculated_confidence"], 0.61)


class NeverSubmitTests(unittest.TestCase):
    def test_real_xss_mentioning_csp_is_kept(self):
        cand = {"title": "Stored XSS in comment body", "cwe": "CWE-79",
                "problem": "No Content-Security-Policy mitigates it.",
                "poc": "<script>alert(1)</script>"}
        self.assertIs(check_never_submit(cand)[0], False)

    def test_csp_word_in_problem_alone_does_not_trigger(self):
        cand = {"title": "Reflected XSS", "problem": "csp is absent", "poc": "<svg onload=alert(1)>"}
        self.assertIs(check_never_submit(cand)[0], False)

    def test_missing_header_title_still_rejected(self):
        self.assertTrue(check_never_submit({"title": "Missing HSTS header", "poc": "None"})[0])

    def test_open_redirect_deferred_then_chained(self):
        redirect = {"id": "r", "title": "Open redirect in login callback", "cwe": "CWE-601",
                    "file": "auth.py", "poc": "GET /cb?next=//evil"}
        token = {"id": "t", "title": "OAuth token leak via Referer", "file": "oauth.py", "poc": "GET /x"}
        self.assertEqual(check_never_submit(dict(redirect), defer_chainable=True), (False, None))
        confirmed, rejected = _apply_chains_and_deferred(
            [dict(redirect, pending_never_submit="Open redirect alone"), token])
        self.assertEqual(len([c for c in confirmed if c["id"].startswith("CHAIN")]), 1)
        self.assertEqual(rejected, [])

    def test_unchained_deferred_is_rejected(self):
        redirect = {"id": "r", "title": "Open redirect", "file": "a.py",
                    "pending_never_submit": "Open redirect alone"}
        confirmed, rejected = _apply_chains_and_deferred([redirect])
        self.assertEqual(confirmed, [])
        self.assertIn("Never-Submit", rejected[0]["rejection_reason"])

    @patch("studio.harness.engine._llm_chat")
    def test_engine_confirms_redirect_plus_token_chain(self, chat):
        chat.return_value = ('{"verdict":"confirmed","calculated_confidence":0.9,'
                             '"direct_entrypoint":0.9,"no_sanitization_found":0.9,'
                             '"exploitation_feasibility":0.9,"poc":"GET /x"}', 1)
        runner = VulnerabilityHarnessRunner(run_id="c", project="local", use_skills=False)
        cands = [{"id": "r", "title": "Open redirect in login callback", "cwe": "CWE-601", "file": ""},
                 {"id": "t", "title": "OAuth token leak via Referer", "file": ""}]
        confirmed, rejected = runner._execute_vvs_validation(".", cands)
        confirmed, more = _apply_chains_and_deferred(confirmed)
        self.assertEqual(len([c for c in confirmed if c.get("chain_links")]), 1)
        self.assertEqual(more, [])


class GateTests(unittest.TestCase):
    def test_gate_reads_vvs_scores(self):
        cand = {"title": "SQL injection", "poc": "' OR 1=1--", "vvs_validation": {"direct_entrypoint": 0.0}}
        ok, msg, _ = evaluate_7question_gate(cand)
        self.assertFalse(ok)
        self.assertIn("Gate Fail [Q1]", msg)

    def test_gate_q4_from_vvs(self):
        cand = {"title": "SQL injection", "poc": "x", "vvs_validation": {"no_sanitization_found": 0.0}}
        self.assertIn("[Q4]", evaluate_7question_gate(cand)[1])

    def test_gate_q7_from_vvs_without_poc(self):
        cand = {"title": "SQL injection", "poc": "", "vvs_validation": {"exploitation_feasibility": 0.1}}
        self.assertIn("[Q7]", evaluate_7question_gate(cand)[1])

    def test_garbage_score_fails_closed(self):
        cand = {"title": "SQL injection", "poc": "x", "vvs_validation": {"direct_entrypoint": "high?"}}
        self.assertFalse(evaluate_7question_gate(cand)[0])


if __name__ == "__main__":
    unittest.main()
