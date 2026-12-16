"""GitLab-issuefunktionerna ska förstå projekt-URL:er och vägra främmande värdar (Issue #194)."""
import io
import json
import unittest
from unittest.mock import MagicMock, patch

from studio.codex import gitlab

SETTINGS = {"gitlab_token": "tok", "gitlab_url": "https://gitlab.example.com"}


def _resp(body):
    r = MagicMock()
    r.__enter__.return_value.read.return_value = json.dumps(body).encode()
    r.__enter__.return_value.headers = {}
    return r


class GitlabSlugTests(unittest.TestCase):
    def setUp(self):
        p = patch.object(gitlab, "setting_str", side_effect=lambda k: SETTINGS.get(k, ""))
        p.start()
        self.addCleanup(p.stop)

    def _urls(self, fn, *args, **kw):
        with patch.object(gitlab.urllib.request, "urlopen", return_value=_resp([])) as op:
            fn(*args, **kw)
        return [c.args[0].full_url if hasattr(c.args[0], "full_url") else c.args[0] for c in op.call_args_list]

    def test_https_and_ssh_urls_map_to_encoded_slug(self):
        cases = (("https://gitlab.example.com/group/sub/proj.git", "group%2Fsub%2Fproj"),
                 ("https://gitlab.example.com/group/sub/proj/-/issues", "group%2Fsub%2Fproj"),
                 ("git@gitlab.example.com:group/proj.git", "group%2Fproj"),
                 ("group/sub/proj", "group%2Fsub%2Fproj"))
        for target, enc in cases:
            with self.subTest(target=target):
                for fn, args in ((gitlab.gitlab_list_issues, ()), (gitlab.gitlab_create_issue, ("t",)),
                                 (gitlab.gitlab_comment_issue, (1, "n")), (gitlab.gitlab_close_issue, (1,))):
                    urls = self._urls(fn, *args, project_slug=target)
                    self.assertTrue(urls, fn.__name__)
                    self.assertIn("/projects/%s/" % enc, urls[0], fn.__name__)

    def test_foreign_host_makes_no_request(self):
        for fn, args in ((gitlab.gitlab_list_issues, ()), (gitlab.gitlab_create_issue, ("t",)),
                         (gitlab.gitlab_comment_issue, (1, "n")), (gitlab.gitlab_close_issue, (1,))):
            with self.subTest(fn=fn.__name__):
                self.assertEqual(self._urls(fn, *args, project_slug="https://evil.example/group/proj"), [])


if __name__ == "__main__":
    unittest.main()
