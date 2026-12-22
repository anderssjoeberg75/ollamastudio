"""Tester för Antigravity & Claude prenumerationsbrygga."""
import io
import json
import subprocess
import unittest
from unittest.mock import MagicMock, patch

from studio.antigravity_bridge import (
    AntigravityStream, antigravity_available, antigravity_models,
    find_agy_bin, format_convo_prompt
)


class TestAntigravityBridge(unittest.TestCase):
    """Tester för abonnemangskoppling mot Gemini och Claude via Antigravity."""

    def test_format_convo_prompt(self):
        messages = [
            {"role": "system", "content": "You are a coding assistant."},
            {"role": "user", "content": "Write a function."},
            {"role": "assistant", "content": "Here it is."},
            {"role": "user", "content": "TOOL RESULT:\nOK"}
        ]
        prompt = format_convo_prompt(messages)
        self.assertIn("### SYSTEM INSTRUCTIONS:\nYou are a coding assistant.", prompt)
        self.assertIn("### USER:\nWrite a function.", prompt)
        self.assertIn("### ASSISTANT (CODEX):\nHere it is.", prompt)
        self.assertIn("### USER:\nTOOL RESULT:\nOK", prompt)

    def test_antigravity_models_contains_gemini_and_claude(self):
        with patch("studio.antigravity_bridge.antigravity_available", return_value=True):
            models = antigravity_models()
            names = [m["name"] for m in models]
            self.assertIn("antigravity:gemini-3.8-flash-medium", names)
            self.assertIn("antigravity:gemini-4-argon-medium", names)
            self.assertIn("antigravity:claude-sonnet-5-5-medium", names)
            self.assertIn("antigravity:claude-opus-5-5-medium", names)

    @patch("studio.config.code_mode", return_value="ask")
    @patch("studio.antigravity_bridge.find_agy_bin", return_value="fake_agy.exe")
    @patch("subprocess.Popen")
    def test_antigravity_stream_yields_ollama_format(self, mock_popen, mock_bin, _mode):
        mock_proc = MagicMock()
        # Simulera NDJSON-ström från agy
        mock_proc.stdout = [
            '{"event":"step_update","step_update":{"state":"ACTIVE","text_delta":"Hej "}}\n',
            '{"event":"step_update","step_update":{"state":"ACTIVE","text_delta":"världen!"}}\n',
            '{"event":"step_update","step_update":{"state":"DONE"}}\n'
        ]
        mock_popen.return_value = mock_proc

        stream = AntigravityStream([{"role": "user", "content": "test"}], "antigravity:gemini-3.8-flash-medium")
        chunks = list(stream)

        self.assertEqual(len(chunks), 2)
        parsed0 = json.loads(chunks[0].decode("utf-8"))
        parsed1 = json.loads(chunks[1].decode("utf-8"))
        self.assertEqual(parsed0["message"]["content"], "Hej ")
        self.assertEqual(parsed1["message"]["content"], "världen!")
        # Utan "fria händer" får den externa agenten inte hoppa över sina godkännanden (#124)
        cmd_args = mock_popen.call_args[0][0]
        self.assertNotIn("--dangerously-skip-permissions", cmd_args)

    @patch("studio.antigravity_bridge.find_agy_bin", return_value="fake_agy.exe")
    @patch("os.path.isdir", return_value=True)
    @patch("subprocess.Popen")
    def test_antigravity_stream_workspace(self, mock_popen, mock_isdir, mock_bin):
        mock_proc = MagicMock()
        mock_proc.stdout = []
        mock_popen.return_value = mock_proc

        stream = AntigravityStream([{"role": "user", "content": "test"}], "gemini-3.8-flash-medium", workspace="/fake/ws")
        cmd_args = mock_popen.call_args[0][0]
        cwd_arg = mock_popen.call_args[1].get("cwd")
        self.assertIn("--add-dir", cmd_args)
        self.assertIn("/fake/ws", cmd_args)
        self.assertEqual(cwd_arg, "/fake/ws")


if __name__ == "__main__":
    unittest.main()


class AntigravityPermissionTests(unittest.TestCase):
    """The external agent must not bypass Studio's permissions (#124)."""

    def _start(self, mode, headless=False, prompt="hi"):
        proc = MagicMock()
        proc.stdout = iter([])
        proc.stderr = iter([])
        with patch("studio.antigravity_bridge.find_agy_bin", return_value="/bin/agy"), \
                patch("studio.config.code_mode", return_value=mode), \
                patch("studio.config.code_enabled", return_value=True), \
                patch("studio.codex.commands.code_run_enabled", return_value=True), \
                patch("studio.config.code_workspace_root", return_value=None), \
                patch.dict("os.environ", {"GITHUB_TOKEN": "ghp_x", "MY_SECRET": "s", "OPENAI_API_KEY": "k"}), \
                patch("subprocess.Popen", return_value=proc) as popen:
            AntigravityStream([{"role": "user", "content": prompt}], "antigravity:m", headless=headless)
        return popen, proc

    def test_skip_permissions_only_in_interactive_full_mode(self):
        popen, _ = self._start("ask")
        self.assertNotIn("--dangerously-skip-permissions", popen.call_args.args[0])
        popen, _ = self._start("full", headless=True)
        self.assertNotIn("--dangerously-skip-permissions", popen.call_args.args[0])
        popen, _ = self._start("full")
        self.assertIn("--dangerously-skip-permissions", popen.call_args.args[0])
        # #220: even in full mode, disabled code_run_enabled must not pass --dangerously-skip-permissions
        proc = MagicMock(stdout=io.BytesIO(b""), stderr=io.BytesIO(b""), stdin=MagicMock())
        with patch("studio.antigravity_bridge.find_agy_bin", return_value="/bin/agy"), \
                patch("studio.config.code_mode", return_value="full"), \
                patch("studio.config.code_enabled", return_value=True), \
                patch("studio.codex.commands.code_run_enabled", return_value=False), \
                patch("studio.config.code_workspace_root", return_value=None), \
                patch("subprocess.Popen", return_value=proc) as popen2:
            AntigravityStream([{"role": "user", "content": "hi"}], "antigravity:m", headless=False)
        self.assertNotIn("--dangerously-skip-permissions", popen2.call_args.args[0])

    def test_prompt_goes_through_stdin_not_argv(self):
        big = "A" * (200 * 1024)
        popen, proc = self._start("ask", prompt=big)
        argv = popen.call_args.args[0]
        self.assertFalse(any(big in a for a in argv))
        self.assertEqual(popen.call_args.kwargs["stdin"], subprocess.PIPE)
        import time
        for _ in range(50):
            if proc.stdin.write.called:
                break
            time.sleep(0.01)
        written = "".join(c.args[0] for c in proc.stdin.write.call_args_list)
        self.assertIn(big, written)

    def test_secrets_are_not_inherited(self):
        popen, _ = self._start("ask")
        env = popen.call_args.kwargs["env"]
        import re
        self.assertFalse([k for k in env if re.search("TOKEN|SECRET|API_KEY|ACCESS_KEY|_KEY$", k, re.I)])
