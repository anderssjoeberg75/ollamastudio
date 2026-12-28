"""Strömningsfel uppströms måste rapporteras som error och aldrig sparas som kompletta svar (Issue #245)."""
import io
import json
import os
import re
import shutil
import socket
import subprocess
import unittest
from unittest.mock import patch

from studio.web.base import BaseHandler
from studio.web.routes_chat import ChatRoutes
from studio.web.routes_codex import CodexRoutes
from studio.web.routes_models import ModelRoutes

APP_JS = os.path.join(os.path.dirname(__file__), "..", "studio", "web", "assets", "app.js")


class _FailingStream:
    def __init__(self, chunks, exc):
        self._chunks = list(chunks)
        self._exc = exc

    def __iter__(self):
        for c in self._chunks:
            yield c
        raise self._exc

    def close(self):
        pass


def _make_handler(cls):
    h = object.__new__(cls)
    h.wfile = io.BytesIO()
    h.send_response = lambda *a, **k: None
    h.send_header = lambda *a, **k: None
    h.end_headers = lambda *a, **k: None
    return h


def _ndjson_lines(buf):
    return [json.loads(line) for line in buf.getvalue().decode("utf-8").splitlines() if line.strip()]


class StreamUpstreamErrorTests(unittest.TestCase):
    def test_proxy_stream_emits_error_on_midstream_timeout(self):
        h = _make_handler(BaseHandler)
        stream = _FailingStream(
            [b'{"message":{"content":"Svaret ar "},"done":false}\n'],
            socket.timeout("timed out"),
        )
        with patch("studio.llama_bridge.detect_backend_type", return_value="ollama"), \
             patch("urllib.request.urlopen", return_value=stream):
            h._proxy_stream("/api/chat", {"model": "m", "messages": []})
        lines = _ndjson_lines(h.wfile)
        self.assertGreaterEqual(len(lines), 2)
        self.assertIn("error", lines[-1])

    def test_chat_with_search_emits_error_on_midstream_timeout_step1_and_step2(self):
        # Step 1 timeout
        h = _make_handler(ChatRoutes)
        stream1 = _FailingStream(
            [b'{"message":{"content":"Svaret ar "},"done":false}\n'],
            socket.timeout("step1 timeout"),
        )
        h._open_chat_stream = lambda *a, **k: stream1
        h._chat_with_search("m", [{"role": "user", "content": "hi"}], None, None)
        lines = _ndjson_lines(h.wfile)
        self.assertIn("error", lines[-1])

        # Step 2 timeout (no footer should follow)
        from studio.websearch import WEBSEARCH_MARKER
        h2 = _make_handler(ChatRoutes)
        s1 = iter([json.dumps({"message": {"content": WEBSEARCH_MARKER + " query"}, "done": True}).encode() + b"\n"])
        class _S1:
            def __iter__(self): return s1
            def close(self): pass
        s2 = _FailingStream([b'{"message":{"content":"Halvt "},"done":false}\n'], socket.timeout("step2 timeout"))
        streams = [_S1(), s2]
        h2._open_chat_stream = lambda *a, **k: streams.pop(0)
        with patch("studio.web.routes_chat.web_search", return_value=[{"title": "T", "url": "https://x.test", "snippet": "s"}]), \
             patch("studio.web.routes_chat.websearch_pages", return_value=0):
            h2._chat_with_search("m", [{"role": "user", "content": "hi"}], None, None)
        lines2 = _ndjson_lines(h2.wfile)
        self.assertIn("error", lines2[-1])
        self.assertFalse(any("https://x.test" in str(l) for l in lines2))

    def test_pull_once_returns_error_on_midstream_timeout(self):
        h = _make_handler(ModelRoutes)
        stream = _FailingStream(
            [b'{"status":"pulling manifest"}\n'],
            socket.timeout("pull timeout"),
        )
        with patch("urllib.request.urlopen", return_value=stream):
            ok, err = h._pull_once("llama3")
        self.assertFalse(ok)
        self.assertTrue(err and "timeout" in err.lower(), f"oväntat fel: {err!r}")

    def test_codex_agent_loop_emits_error_on_upstream_error_line(self):
        for scratch_root in (None, "."):
            with self.subTest(scratch=(scratch_root is None)):
                h = _make_handler(CodexRoutes)
                events = []
                h._emit = events.append
                class _ErrStream:
                    def __iter__(self):
                        yield b'{"error": "upstream rate limit"}\n'
                    def close(self): pass
                h._open_chat_stream = lambda *a, **k: _ErrStream()
                with patch("studio.web.routes_codex.code_workspace_root", return_value=scratch_root), \
                     patch("studio.web.routes_codex.code_mode", return_value="ask"), \
                     patch("studio.web.routes_codex.code_max_steps", return_value=3), \
                     patch("studio.web.routes_codex.agent_system_prompt", return_value="sys"):
                    h._run_agent("m", [{"role": "user", "content": "hi"}], None)
                errs = [e for e in events if e.get("type") == "error"]
                self.assertTrue(errs, f"förväntade error-händelse men fick: {events}")
                self.assertIn("rate limit", errs[0]["text"])

    @unittest.skipUnless(shutil.which("node"), "node saknas")
    def test_frontend_sendChat_marks_interrupted_stream_and_skips_memWrite(self):
        with open(APP_JS, encoding="utf-8") as f:
            src = f.read()
        m = re.search(r"async function sendChat\(", src)
        self.assertIsNotNone(m)
        start = m.start()
        depth = 0
        for i in range(src.index("{", start), len(src)):
            depth += {"{": 1, "}": -1}.get(src[i], 0)
            if depth == 0:
                fn_src = src[start:i + 1]
                break
        script = r"""
let chatController = null;
let chatMessages = [];
let currentConvoId = 'c1';
let cfg = {websearch: false, memory: true};
let memWrites = [];
let rendered = false;
function memWrite(q, a){ memWrites.push({q, a}); }
function renderChat(){ rendered = true; }
function autoPreviewGeneratedCode(){}
function addCumulativeTokens(){}
function toast(){}
function headers(){ return {}; }
function chatOptions(){ return {}; }
function chatSystemPrompt(){ return ''; }
function autoGrow(){}
function renderAttachments(){}
function saveCurrentConvo(){}
function stripDataUrl(x){ return x; }
function updateChatSendBtn(){}
const box = {lastChild:{textContent:'', style:{}}, scrollTop:0, scrollHeight:0};
const els = {
  chatInput: {value: 'Hello'},
  chatModel: {value: 'llama3'},
  chatBackend: {value: ''},
  chatSys: {value: ''},
  chatMessages: box,
  chatSend: {innerHTML: ''},
  csWebsearch: {checked: false},
  csMemory: {checked: true},
};
const document = { getElementById(id){ return els[id] || null; } };
let pendingImages = [];
function renderPendingImages(){}
let modeStream = 'truncated';
async function api(){
  const enc = new TextEncoder();
  const chunks = modeStream === 'truncated'
    ? [enc.encode('{"message":{"content":"Halvt svar"},"done":false}\n')]
    : [enc.encode('{"message":{"content":"Helt svar"},"done":true}\n')];
  let idx = 0;
  return {
    ok: true, status: 200,
    body: {
      getReader(){
        return {
          async read(){
            if(idx < chunks.length) return {done: false, value: chunks[idx++]};
            return {done: true, value: undefined};
          }
        };
      }
    }
  };
}
""" + fn_src + r"""
(async () => {
  modeStream = 'truncated';
  await sendChat();
  const truncMsg = chatMessages[chatMessages.length - 1].content;
  const truncMem = memWrites.length;
  els.chatInput.value = 'Hello 2';
  modeStream = 'complete';
  await sendChat();
  const okMsg = chatMessages[chatMessages.length - 1].content;
  const okMem = memWrites.length;
  console.log(JSON.stringify({truncMsg, truncMem, okMsg, okMem}));
})();
"""
        out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=15)
        self.assertEqual(out.returncode, 0, out.stderr)
        res = json.loads(out.stdout)
        self.assertIn("stream interrupted", res["truncMsg"].lower())
        self.assertEqual(res["truncMem"], 0, "Trunkerat svar fick inte sparas i Mem0")
        self.assertEqual(res["okMem"], 1, "Komplett svar ska sparas i Mem0")


if __name__ == "__main__":
    unittest.main()
