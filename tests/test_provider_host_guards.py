"""Host- och provider-spärrar i github_fetch_repo och gitlab_create_mr samt borttagning av död kod (Issue #235)."""
import unittest
from unittest.mock import patch

from studio.codex import github, gitlab, gitops


class ProviderHostGuardTests(unittest.TestCase):
    def test_github_fetch_repo_rejects_foreign_hosts(self):
        """En icke-GitHub-URL får aldrig tyst klonas som github.com/<samma sökväg>."""
        for bad in (
            "https://gitlab.example.com/acme/payments",
            "http://evil.example/acme/payments.git",
            "git@gitlab.example.com:acme/payments.git",
            "https://notgithub.com/acme/payments",
        ):
            with self.subTest(bad=bad):
                with patch.object(github, "_git") as mock_git, \
                     patch.object(github, "git_available", return_value=True), \
                     patch.object(github, "setting_str", return_value="ghp_test"):
                    ok, msg, path = github.github_fetch_repo(bad)
                self.assertFalse(ok, f"{bad} borde ha avvisats men gav: {msg}")
                mock_git.assert_not_called()

    def test_github_fetch_repo_accepts_github_urls_and_slugs(self):
        for good in (
            "acme/payments",
            "https://github.com/acme/payments",
            "https://github.com/acme/payments.git",
            "https://www.github.com/acme/payments",
            "git@github.com:acme/payments.git",
        ):
            with self.subTest(good=good):
                with patch.object(github, "_git", return_value=(0, "main", "")) as mock_git, \
                     patch.object(github, "git_available", return_value=True), \
                     patch.object(github, "setting_str", return_value="ghp_test"), \
                     patch.object(github, "code_repos_root", return_value="/tmp/repos"), \
                     patch("os.path.isdir", return_value=False):
                    ok, msg, _ = github.github_fetch_repo(good)
                self.assertTrue(ok, f"{good} borde godkännas men gav: {msg}")
                self.assertTrue(mock_git.called)

    def test_gitlab_create_mr_rejects_non_gitlab_provider(self):
        """gitlab_create_mr måste vägra när origin pekar på GitHub (inte GitLab)."""
        with patch.object(gitlab, "setting_str", return_value="glpat-tok"), \
             patch.object(gitlab, "git_remote_info",
                          return_value={"provider": "github", "slug": "x/y", "host": "github.com"}), \
             patch("urllib.request.urlopen") as mock_open:
            ok, msg = gitlab.gitlab_create_mr("Fix", "body", target_branch="main", source_branch="feat")
        self.assertFalse(ok)
        mock_open.assert_not_called()

    def test_dead_authed_push_url_helpers_removed(self):
        """Död kod med token i URL får inte finnas kvar i gitops."""
        self.assertFalse(hasattr(gitops, "_authed_push_url"))
        self.assertFalse(hasattr(gitops, "_authed_gitlab_push_url"))


if __name__ == "__main__":
    unittest.main()
