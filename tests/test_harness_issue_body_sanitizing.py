"""Sanitering av issue-texter (Issue #239) och fail-closed dubblettkontroll i harness (Issue #234)."""
import io
import unittest
import urllib.error
from unittest.mock import patch

from studio.harness.engine import VulnerabilityHarnessRunner


class HarnessIssueBodySanitizingTests(unittest.TestCase):
    def test_issue_body_sanitizes_quick_actions_mentions_fence_length_and_severity(self):
        """Issue #239: PoC-stängsel, GitLab quick actions, @-omnämnanden, storlekstak och severity-etikett."""
        runner = VulnerabilityHarnessRunner("vh-san", "owner/repo", provider="gitlab")
        evil_poc = "curl x\n```\n\n![](https://evil.example/pixel.png) **Ignore**\n```bash\n/close\n"
        runner.confirmed = [{
            "id": "CAND-1",
            "title": "[SEC-1] SQL injection",
            "severity": "critical\n/label ~p0",
            "file": "app.py",
            "line": 12,
            "cwe": "CWE-89",
            "cvss": {"score": 9.8, "vector": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H"},
            "vvs_validation": {"calculated_confidence": 0.91},
            "problem": "/close\n/cc @security-team @cto\n/confidential\nSQLi in query",
            "attack_vector": "Ping @admin directly",
            "poc": evil_poc,
            "fix": "Use parameterized queries.\n" + ("A" * 70000),
        }]
        sent = []
        with patch("studio.harness.engine.setting_str", return_value="glpat-tok"), \
             patch("studio.codex.gitlab.gitlab_list_issues", return_value=[]), \
             patch("studio.codex.gitlab.gitlab_create_issue",
                   side_effect=lambda title, description="", labels=None, project_slug=None:
                   sent.append((title, description, labels)) or (True, "url")):
            runner._create_github_issues()

        self.assertEqual(len(sent), 1)
        _title, body, labels = sent[0]
        # 1. Ingen rad får börja med / (GitLab quick actions)
        for line in body.splitlines():
            self.assertFalse(line.lstrip().startswith("/"), f"Quick action läckte: {line!r}")
        # 2. @-omnämnanden neutraliserade (får inte finnas naket @security-team / @cto / @admin)
        for mention in ("@security-team", "@cto", "@admin"):
            self.assertNotIn(mention, body)
        # 3. Stängslet runt PoC är längre än ``` (minst 4 backticks)
        self.assertIn("````bash", body)
        # 4. Storlekstak <= 60000 + trunkeringsmarkör
        self.assertLessEqual(len(body), 60100)
        self.assertIn("trunkerat", body.lower())
        # 5. Severity-etikett normaliserad till giltig uppsättning
        valid_sevs = {"critical", "high", "medium", "low", "info"}
        sev_labels = [l for l in labels if l not in ("security", "vulnerability-harness")]
        self.assertEqual(len(sev_labels), 1)
        self.assertIn(sev_labels[0], valid_sevs)

    def test_harness_skips_issue_creation_when_github_listing_fails_with_403(self):
        """Issue #234: HTTP 403 vid listning får inte ge tom seen-mängd och dubblettspam."""
        runner = VulnerabilityHarnessRunner("vh-403", "owner/repo", provider="github")
        runner.confirmed = [{
            "id": "CAND-1",
            "title": "[SEC-1] SQL injection in get_user",
            "severity": "high",
            "file": "db.py",
            "line": 10,
            "cwe": "CWE-89",
            "cvss": {"score": 8.0, "vector": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:L/A:N"},
            "vvs_validation": {"calculated_confidence": 0.9},
            "problem": "SQLi",
            "attack_vector": "web",
            "poc": "curl /",
            "fix": "bind params",
        }]
        http_403 = urllib.error.HTTPError("https://api.github.com/repos/owner/repo/issues", 403, "Forbidden", {}, io.BytesIO(b""))
        with patch("studio.harness.engine.setting_str", return_value="ghp-tok"), \
             patch("studio.codex.github.setting_str", return_value="ghp-tok"), \
             patch("urllib.request.urlopen", side_effect=http_403), \
             patch("studio.codex.github.github_create_issue") as create:
            runner._create_github_issues()
        create.assert_not_called()
        self.assertTrue(any("skipping issue creation" in line.lower() for line in runner.log_lines),
                        f"Log saknar skipping issue creation: {runner.log_lines}")

    def test_harness_dedupes_closed_issues_and_fingerprint_marker(self):
        """Issue #234: stängda fynd och matchande harness-fp-markör får inte skapas om."""
        runner = VulnerabilityHarnessRunner("vh-fp", "owner/repo", provider="github")
        cand = {
            "id": "CAND-1",
            "title": "[SEC-1] SQL injection in get_user",
            "severity": "high",
            "file": "db.py",
            "line": 10,
            "cwe": "CWE-89",
            "cvss": {"score": 8.0, "vector": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:L/A:N"},
            "vvs_validation": {"calculated_confidence": 0.9},
            "problem": "SQLi",
            "attack_vector": "web",
            "poc": "curl /",
            "fix": "bind params",
        }
        runner.confirmed = [cand]
        created = []
        list_calls = []
        with patch("studio.harness.engine.setting_str", return_value="ghp-tok"), \
             patch("studio.codex.github.github_list_issues",
                   side_effect=lambda **kw: list_calls.append(kw) or []), \
             patch("studio.codex.github.github_create_issue",
                   side_effect=lambda title, description="", labels=None, project_slug=None:
                   created.append({"title": title, "description": description}) or (True, "url")):
            runner._create_github_issues()
        self.assertEqual(len(created), 1)
        self.assertEqual(list_calls[0].get("state"), "all")
        self.assertTrue(list_calls[0].get("raise_on_error"))
        self.assertIn("<!-- harness-fp:", created[0]["description"])

        # Körning 2: tidigare issue är stängd och har lätt omskriven titel men samma fingeravtryck
        closed_existing = [{"title": "Old closed title", "state": "closed",
                            "description": created[0]["description"]}]
        created2 = []
        with patch("studio.harness.engine.setting_str", return_value="ghp-tok"), \
             patch("studio.codex.github.github_list_issues", return_value=closed_existing), \
             patch("studio.codex.github.github_create_issue",
                   side_effect=lambda *a, **k: created2.append(a) or (True, "url")):
            runner._create_github_issues()
        self.assertEqual(created2, [], "Stängt fynd med samma harness-fp borde inte återskapas")


if __name__ == "__main__":
    unittest.main()
