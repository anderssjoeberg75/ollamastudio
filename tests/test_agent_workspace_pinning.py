"""En interaktiv Codex-körning måste låsas till sin ursprungliga arbetsyta (Issue #238)."""
import io
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from studio.codex import permissions
from studio.web.routes_codex import CodexRoutes


class _FakeStream:
    def __init__(self, lines):
        self._lines = list(lines)

    def __iter__(self):
        return iter(self._lines)

    def close(self):
        pass


class AgentWorkspacePinningTests(unittest.TestCase):
    def test_approved_write_lands_in_original_workspace_after_global_switch(self):
        """Om code_workspace byts från A till B medan godkännandet väntar ska skrivningen ändå hamna i A."""
        with tempfile.TemporaryDirectory() as dir_a, tempfile.TemporaryDirectory() as dir_b:
            current_ws = [dir_a]
            turns = [
                _FakeStream([
                    json.dumps({"message": {"content": 'TOOL write_file {"path": "app.py", "content": "hello = 1\\n"}'}, "done": True}).encode()
                ]),
                _FakeStream([
                    json.dumps({"message": {"content": "All done."}, "done": True}).encode()
                ]),
            ]
            turn_idx = [0]

            routes = object.__new__(CodexRoutes)
            routes.wfile = io.BytesIO()
            routes.send_response = lambda *a, **k: None
            routes.send_header = lambda *a, **k: None
            routes.end_headers = lambda *a, **k: None

            def open_stream(*a, **k):
                i = turn_idx[0]
                turn_idx[0] += 1
                return turns[i]

            events = []
            def emit(ev):
                events.append(ev)
                if ev.get("type") == "ask":
                    # Byt global arbetsyta till B innan användaren godkänner skrivningen!
                    current_ws[0] = dir_b
                    permissions.approval_answer(ev["id"], allow=True, always=False)

            routes._open_chat_stream = open_stream
            routes._emit = emit

            with patch("studio.config.setting_str", side_effect=lambda k: current_ws[0] if k == "code_workspace" else ""), \
                 patch("studio.web.routes_codex.code_mode", return_value="ask"), \
                 patch("studio.web.routes_codex.code_max_steps", return_value=5):
                routes._run_agent("test-model", [{"role": "user", "content": "create app.py"}], None)

            self.assertTrue(os.path.isfile(os.path.join(dir_a, "app.py")),
                            "app.py borde ha skrivits i ursprungliga mappen A")
            self.assertFalse(os.path.isfile(os.path.join(dir_b, "app.py")),
                             "app.py fick inte läcka över till den nya mappen B")


if __name__ == "__main__":
    unittest.main()
