"""GitLab listing and search-chat error handling regressions."""
import io
import json
import unittest
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

from studio.codex import gitlab
from studio.web import routes_chat


class GitLabPaginationTests(unittest.TestCase):
    def setUp(self):
        gitlab._repos_cache.update({"at": 0, "items": [], "key": None})
        self.addCleanup(gitlab._repos_cache.update, {"at": 0, "items": [], "key": None})
        self.settings = {"gitlab_token": "token-a", "gitlab_url": "https://a.example"}
        patcher = patch.object(gitlab, "setting_str", side_effect=lambda key: self.settings.get(key, ""))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_pages_cache_identity_and_force(self):
        def request(req, **kwargs):
            page = int(parse_qs(urlsplit(req.full_url).query).get("page", ["1"])[0])
            prefix = urlsplit(req.full_url).hostname
            data = [{"path_with_namespace": f"{prefix}/p{i}"} for i in range((page-1)*100, min(page*100, 150))]
            response = MagicMock()
            response.read.return_value = json.dumps(data).encode()
            response.headers = {"X-Next-Page": "2" if page == 1 else ""}
            response.__enter__.return_value = response
            return response
        with patch.object(gitlab.urllib.request, "urlopen", side_effect=request) as fetch:
            items, err = gitlab.gitlab_list_repos()
            self.assertIsNone(err)
            self.assertEqual(len(items), 150)
            self.assertEqual(fetch.call_count, 2)
            self.settings["gitlab_url"] = "https://b.example"
            self.assertTrue(gitlab.gitlab_list_repos()[0][0]["slug"].startswith("b.example/"))
            before = fetch.call_count
            self.settings["gitlab_token"] = "token-b"
            gitlab.gitlab_list_repos()
            self.assertGreater(fetch.call_count, before)
            before = fetch.call_count
            gitlab.gitlab_list_repos(force=True)
            self.assertGreater(fetch.call_count, before)


class SearchStreamTests(unittest.TestCase):
    def test_errors_in_either_stream_are_emitted(self):
        for stage in (1, 2):
            with self.subTest(stage=stage):
                handler = object.__new__(routes_chat.ChatRoutes)
                handler.send_response = MagicMock()
                handler.send_header = MagicMock()
                handler.end_headers = MagicMock()
                handler._emit = MagicMock()
                handler._emit_content = MagicMock()
                error = io.BytesIO(b'[1,2]\n{"message":[]}\n{"error":"runner failed"}\n')
                first = io.BytesIO((json.dumps({"message": {"content": routes_chat.WEBSEARCH_MARKER + " query"}}) + "\n").encode())
                handler._open_chat_stream = MagicMock(side_effect=[error] if stage == 1 else [first, error])
                with patch.object(routes_chat, "web_search", return_value=[]), patch.object(routes_chat, "websearch_pages", return_value=0):
                    handler._chat_with_search("model", [], {}, "http://unused")
                handler._emit.assert_any_call({"error": "runner failed"})
