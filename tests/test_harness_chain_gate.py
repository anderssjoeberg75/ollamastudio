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


class PlaceholderSecretAndCiGateTests(unittest.TestCase):
    """TDD-tester för #329 (platshållare i dokumentation/kod) och #330 (CI-hemligheter, fel CWE-89, PR:N)."""

    def test_placeholder_secrets_are_rejected_for_cwe_798_including_swedish_and_prefixed(self):
        from studio.harness.validation_gate import is_placeholder_secret

        placeholders = [
            "YOUR_API_KEY",
            "Bearer YOUR_PERSONAL_API_KEY",
            "DIN_NYCKEL",
            "<token>",
            "xxxx",
            "changeme",
            "$API_KEY",
            "${{ secrets.OPENAI_API_KEY }}",
            "sk_YOUR_KEY",
        ]
        for ph in placeholders:
            with self.subTest(placeholder=ph):
                self.assertTrue(is_placeholder_secret(ph), f"Expected placeholder: {ph!r}")
                cand = {
                    "title": "[SEC-1] Hardcoded API Key in cURL Command",
                    "cwe": "CWE-798",
                    "file": "docs/api.html",
                    "line": 12,
                    "problem": f"The API key '{ph}' is hardcoded in the page.",
                    "poc": f"curl -H 'Authorization: {ph}' https://api.example.com/v1/chat",
                }
                src = f'12: curl -H "Authorization: {ph}" https://api.example.com/v1/chat'
                is_ns, _ = check_never_submit(cand, code_context=src)
                gate_ok, _, _ = evaluate_7question_gate(cand, code_context=src)
                self.assertTrue(is_ns or not gate_ok, f"Placeholder {ph!r} should not pass validation")

    def test_placeholder_on_source_line_rejected_even_if_model_invents_poc_value(self):
        cand = {
            "title": "Hardcoded API key in config.py",
            "cwe": "CWE-798",
            "file": "config.py",
            "line": 4,
            "problem": "API key is hardcoded in source file.",
            "poc": "curl -H 'Authorization: Bearer real_looking_payload' http://localhost:8080",
        }
        code_ctx = '3: # Exempelkonfiguration\n4: API_KEY = "DIN_NYCKEL"\n5: TIMEOUT = 10'
        is_ns, _ = check_never_submit(cand, code_context=code_ctx)
        self.assertTrue(is_ns)

    @patch("studio.harness.engine._llm_chat")
    def test_real_random_secret_passes_placeholder_filter(self, mock_chat):
        from studio.harness.validation_gate import is_placeholder_secret
        import tempfile
        import os

        # Bygg slumplikt nyckelvärde dynamiskt så gitleaks aldrig flaggar testfilen
        real_key = "sk_" + "".join(["a9F3", "kL2m", "Q8vR", "5tX1", "zN7p", "W4cJ", "6yB0", "hD8q"])
        self.assertFalse(is_placeholder_secret(real_key))

        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "settings.py"), "w", encoding="utf-8") as fh:
                fh.write(f'OPENAI_KEY = "{real_key}"\n')
            mock_chat.return_value = (
                '{"verdict":"confirmed","taint_confirms_flow":0.9,"no_sanitization_found":1.0,'
                '"direct_entrypoint":0.9,"exploitation_feasibility":0.9,"calculated_confidence":0.92,'
                '"cvss_vector":"CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:N",'
                '"poc":"Extract key from settings.py line 1 and authenticate against API"}',
                10,
            )
            runner = VulnerabilityHarnessRunner(run_id="t-real-sec", project="local", use_skills=False)
            cands = [{
                "id": "CAND-1",
                "title": "[SEC-1] Hardcoded production API key in settings.py",
                "cwe": "CWE-798",
                "severity": "high",
                "file": "settings.py",
                "line": 1,
                "problem": f"Live API key '{real_key}' is committed directly in settings.py.",
                "poc": "Read OPENAI_KEY from settings.py",
            }]
            confirmed, rejected = runner._execute_vvs_validation(tmp, cands)
        self.assertEqual(len(confirmed), 1)
        self.assertEqual(rejected, [])

    def test_mismatched_cwe_89_without_database_does_not_bypass_never_submit(self):
        cand = {
            "title": "Missing HSTS header on web server",
            "cwe": "CWE-89",
            "problem": "Strict-Transport-Security header is omitted from HTTP responses.",
            "source_to_sink": "HTTP response headers",
            "poc": "None",
        }
        is_ns, _ = check_never_submit(cand)
        self.assertTrue(is_ns)

    @patch("studio.harness.engine._llm_chat")
    def test_safe_workflow_dispatch_ci_secrets_with_wrong_cwe_89_and_pr_n_is_rejected(self, mock_chat):
        import tempfile
        import os

        workflow_yaml = (
            "name: Manual Release Audit\n"
            "on:\n"
            "  workflow_dispatch:\n"
            "permissions:\n"
            "  contents: read\n"
            "jobs:\n"
            "  audit:\n"
            "    runs-on: ubuntu-latest\n"
            "    steps:\n"
            "      - uses: actions/checkout@v4\n"
            "      - name: Run provider check\n"
            "        env:\n"
            "          PROVIDER_API_KEY: ${{ secrets.PROVIDER_API_KEY }}\n"
            "        run: python3 scripts/check.py\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            wf_dir = os.path.join(tmp, ".github", "workflows")
            os.makedirs(wf_dir, exist_ok=True)
            with open(os.path.join(wf_dir, "audit.yml"), "w", encoding="utf-8") as fh:
                fh.write(workflow_yaml)

            mock_chat.return_value = (
                '{"verdict":"confirmed","taint_confirms_flow":0.9,"no_sanitization_found":0.9,'
                '"direct_entrypoint":0.8,"exploitation_feasibility":0.9,"calculated_confidence":0.88,'
                '"cvss_vector":"CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H",'
                '"poc":"curl -X POST -H \\"Authorization: Bearer <GITHUB_WRITE_TOKEN>\\" '
                'https://api.github.com/repos/o/r/actions/workflows/audit.yml/dispatches -d \'{\\"ref\\":\\"main\\"}\'"}',
                10,
            )
            runner = VulnerabilityHarnessRunner(run_id="t-ci-safe", project="local", use_skills=False)
            cands = [{
                "id": "CAND-1",
                "title": "[SEC-1] Insufficient Credential Hygiene in GitHub Actions workflow",
                "cwe": "CWE-89",
                "severity": "critical",
                "file": ".github/workflows/audit.yml",
                "line": 14,
                "problem": "Workflow injects ${{ secrets.PROVIDER_API_KEY }} into step environment variables.",
                "source_to_sink": "secrets.PROVIDER_API_KEY -> env.PROVIDER_API_KEY",
                "attack_vector": "Trigger workflow_dispatch via GitHub API.",
                "poc": 'curl -X POST -H "Authorization: Bearer <GITHUB_WRITE_TOKEN>" https://api.github.com/repos/o/r/actions/workflows/audit.yml/dispatches',
            }]
            confirmed, rejected = runner._execute_vvs_validation(tmp, cands)
        self.assertEqual(confirmed, [])
        self.assertEqual(len(rejected), 1)

    @patch("studio.harness.engine._llm_chat")
    def test_dangerous_pull_request_target_checkout_still_confirmed(self, mock_chat):
        import tempfile
        import os

        vuln_yaml = (
            "name: PR Check\n"
            "on:\n"
            "  pull_request_target:\n"
            "jobs:\n"
            "  test:\n"
            "    runs-on: ubuntu-latest\n"
            "    steps:\n"
            "      - uses: actions/checkout@v4\n"
            "        with:\n"
            "          ref: ${{ github.event.pull_request.head.sha }}\n"
            "      - env:\n"
            "          DEPLOY_TOKEN: ${{ secrets.DEPLOY_TOKEN }}\n"
            "        run: ./run_tests.sh\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            wf_dir = os.path.join(tmp, ".github", "workflows")
            os.makedirs(wf_dir, exist_ok=True)
            with open(os.path.join(wf_dir, "pr.yml"), "w", encoding="utf-8") as fh:
                fh.write(vuln_yaml)

            mock_chat.return_value = (
                '{"verdict":"confirmed","taint_confirms_flow":0.95,"no_sanitization_found":1.0,'
                '"direct_entrypoint":0.95,"exploitation_feasibility":0.95,"calculated_confidence":0.96,'
                '"cvss_vector":"CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:C/C:H/I:H/A:N",'
                '"poc":"Open a fork PR modifying run_tests.sh to exfiltrate DEPLOY_TOKEN"}',
                10,
            )
            runner = VulnerabilityHarnessRunner(run_id="t-ci-vuln", project="local", use_skills=False)
            cands = [{
                "id": "CAND-1",
                "title": "[SEC-1] Untrusted PR checkout under pull_request_target exposes secrets",
                "cwe": "CWE-78",
                "severity": "critical",
                "file": ".github/workflows/pr.yml",
                "line": 10,
                "problem": "pull_request_target checks out untrusted fork head SHA and executes ./run_tests.sh with DEPLOY_TOKEN in env.",
                "source_to_sink": "github.event.pull_request.head.sha -> actions/checkout -> ./run_tests.sh",
                "poc": "Open fork PR modifying run_tests.sh",
            }]
            confirmed, rejected = runner._execute_vvs_validation(tmp, cands)
        self.assertEqual(len(confirmed), 1)
        self.assertEqual(rejected, [])

    @patch("studio.harness.engine._llm_chat")
    def test_pr_n_vector_with_authenticated_token_poc_is_downgraded(self, mock_chat):
        mock_chat.return_value = (
            '{"verdict":"confirmed","taint_confirms_flow":0.9,"no_sanitization_found":0.9,'
            '"direct_entrypoint":0.8,"exploitation_feasibility":0.9,"calculated_confidence":0.88,'
            '"cvss_vector":"CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H",'
            '"poc":"curl -H \\"Authorization: Bearer <ADMIN_SESSION_TOKEN>\\" \'http://localhost:8080/api/admin/export?table=users;DROP+TABLE+x\'"}',
            10,
        )
        runner = VulnerabilityHarnessRunner(run_id="t-pr-down", project="local", use_skills=False)
        cands = [{
            "id": "CAND-1",
            "title": "[SEC-1] SQL injection in admin export endpoint",
            "cwe": "CWE-89",
            "severity": "high",
            "file": "admin.py",
            "line": 20,
            "problem": "Authenticated admin endpoint concatenates table parameter into SQL query.",
            "source_to_sink": "request.args['table'] -> cursor.execute",
            "attack_vector": "Requires authenticated admin token.",
        }]
        confirmed, _ = runner._execute_vvs_validation(".", cands)
        self.assertEqual(len(confirmed), 1)
        self.assertNotIn("/PR:N/", confirmed[0]["cvss"]["vector"])
        self.assertLess(confirmed[0]["cvss"]["score"], 9.8)

    def test_ci_yaml_check_has_no_redos_on_long_indented_run_block(self):
        import time
        long_yaml = "on: workflow_dispatch\njobs:\n  j:\n    steps:\n      - env:\n          K: ${{ secrets.K }}\n        run: |\n"
        long_yaml += "".join(f"          echo step_{i}\n" for i in range(250))
        cand = {
            "title": "Insufficient Credential Hygiene in workflow",
            "file": ".github/workflows/long.yml",
            "problem": "Uses ${{ secrets.K }} in env:",
            "poc": "None",
        }
        t0 = time.monotonic()
        is_ns, _ = check_never_submit(cand, code_context=long_yaml)
        elapsed = time.monotonic() - t0
        self.assertTrue(is_ns)
        self.assertLess(elapsed, 0.05, f"CI check took too long ({elapsed:.3f}s)")

    def test_getenv_with_real_hardcoded_fallback_is_not_treated_as_placeholder(self):
        real_fb = "prodSecret_" + "".join(["9x7Q", "mP4v", "L8nK", "2wR5", "tY1z", "B6cF"])
        src = f'10: JWT_SECRET = os.getenv("JWT_SECRET", "{real_fb}")'
        cand = {
            "title": "Hardcoded fallback secret in config.py",
            "cwe": "CWE-798",
            "file": "config.py",
            "line": 10,
            "problem": "os.getenv has a live production fallback secret.",
            "poc": "Omit JWT_SECRET env var or read source.",
        }
        self.assertFalse(check_never_submit(cand, code_context=src)[0])

    @patch("studio.harness.engine._llm_chat")
    def test_workflow_dispatch_with_inputs_command_injection_is_kept_and_pr_downgraded(self, mock_chat):
        import os
        import tempfile

        vuln_wf = (
            "on:\n  workflow_dispatch:\n    inputs:\n      tag:\n        required: true\n"
            "jobs:\n  rel:\n    runs-on: ubuntu-latest\n    steps:\n"
            "      - env:\n          TOK: ${{ secrets.TOK }}\n"
            "        run: |\n          echo deploying\n          ./deploy.sh ${{ inputs.tag }}\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            wf_dir = os.path.join(tmp, ".github", "workflows")
            os.makedirs(wf_dir, exist_ok=True)
            with open(os.path.join(wf_dir, "rel.yml"), "w", encoding="utf-8") as fh:
                fh.write(vuln_wf)
            mock_chat.return_value = (
                '{"verdict":"confirmed","taint_confirms_flow":0.95,"no_sanitization_found":1.0,'
                '"direct_entrypoint":0.8,"exploitation_feasibility":0.9,"calculated_confidence":0.92,'
                '"cvss_vector":"CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H",'
                '"poc":"curl -X POST -H \\"Authorization: Bearer <WRITE_TOKEN>\\" '
                'https://api.github.com/repos/o/r/actions/workflows/rel.yml/dispatches -d \'{\\"inputs\\":{\\"tag\\":\\"x;id\\"}}\'"}',
                10,
            )
            runner = VulnerabilityHarnessRunner(run_id="t-wf-inj", project="local", use_skills=False)
            cands = [{
                "id": "CAND-1",
                "title": "[SEC-1] Command injection via workflow_dispatch inputs.tag",
                "cwe": "CWE-78",
                "severity": "high",
                "file": ".github/workflows/rel.yml",
                "line": 12,
                "problem": "Untrusted ${{ inputs.tag }} interpolated directly in run: shell script.",
                "source_to_sink": "inputs.tag -> run: ./deploy.sh ${{ inputs.tag }}",
            }]
            confirmed, rejected = runner._execute_vvs_validation(tmp, cands)
        self.assertEqual(len(confirmed), 1)
        self.assertEqual(rejected, [])
        self.assertIn("/PR:H/", confirmed[0]["cvss"]["vector"])


if __name__ == "__main__":
    unittest.main()
