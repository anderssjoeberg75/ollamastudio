"""Invalid SSE records and upstream errors in the llama-server adapter."""
import json
import unittest
from unittest.mock import MagicMock, patch

from studio.llama_bridge import LlamaServerStream


class LlamaStreamInvalidEventsTests(unittest.TestCase):
    def test_non_object_events_do_not_discard_following_content(self):
        response = MagicMock()
        response.__iter__.return_value = iter([
            b'data: 1\n', b'data: []\n',
            b'data: {"choices":[{"delta":{"content":"hello"}}]}\n', b'data: [DONE]\n'])
        with patch("urllib.request.urlopen", return_value=response):
            result = [json.loads(line) for line in LlamaServerStream("http://localhost", [])]
        self.assertEqual(result[0]["message"]["content"], "hello")
        self.assertTrue(result[-1]["done"])
        response.close.assert_called_once()

    def test_upstream_error_is_forwarded_and_stops_stream(self):
        response = MagicMock()
        response.__iter__.return_value = iter([
            b'data: {"error":{"message":"out of memory"}}\n',
            b'data: {"choices":[{"delta":{"content":"late"}}]}\n'])
        with patch("urllib.request.urlopen", return_value=response):
            result = [json.loads(line) for line in LlamaServerStream("http://localhost", [])]
        self.assertEqual(result, [{"error": "out of memory", "done": True}])
        response.close.assert_called_once()
