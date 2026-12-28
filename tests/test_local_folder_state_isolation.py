"""Lokalt mappläge: localAlways och localUndo måste isoleras per körning och mapp (Issue #261)."""
import json
import os
import re
import shutil
import subprocess
import unittest

APP_JS = os.path.join(os.path.dirname(__file__), "..", "studio", "web", "assets", "app.js")


def _function_body(src, name):
    m = re.search(r"(async\s+)?function " + re.escape(name) + r"\(", src)
    if not m:
        raise AssertionError("missing function " + name)
    start = m.start()
    depth = 0
    for i in range(src.index("{", start), len(src)):
        depth += {"{": 1, "}": -1}.get(src[i], 0)
        if depth == 0:
            return src[start:i + 1]


MOCK_ENV = r"""
const CODE_MODE_HINTS = {ask:'a', auto_edit:'e', full:'f'};
let cfg = {code_mode: 'ask', code_steps: 5};
let askSeq = 0;
let codeEditSeq = 0;
let codeController = null;
let localDir = null;
let localDirName = '';
let FS_OK = true;
const LOCAL_SKIP = new Set(['.git']);
let dialogsShown = 0;
let toasts = [];
let codeMessages = [];
function esc(s){ return String(s||''); }
function diffToHtml(s){ return String(s||''); }
function toast(m, err){ toasts.push({m, err: !!err}); }
function updateCodeView(){}
function loadLocalTree(){}
function noteWrite(){}
function appendBatchBar(){}
function mdToHtml(s){ return s; }
function agentLocalSys(){ return 'sys'; }
function codeMsgText(s){ return s; }
function codeLogEl(){ return {scrollTop:0, scrollHeight:0}; }
function mkNode(html){
  const buttons = [
    {dataset:{a:'1'}, onclick:null},
    {dataset:{a:'2'}, onclick:null},
    {dataset:{a:'0'}, onclick:null},
  ];
  const node = {
    classList:{add(){}},
    scrollIntoView(){},
    remove(){},
    querySelector(sel){
      if(sel==='.ah') return {insertAdjacentHTML(){}};
      if(sel==='.state') return {textContent:''};
      if(sel==='.acts2 button') return buttons[0];
      return null;
    },
    querySelectorAll(){ return buttons; },
  };
  if(html && html.includes('code-ask')){
    dialogsShown++;
    // Auto-klicka "Allow always" i första dialogen, "Allow" i efterföljande
    setTimeout(()=>{ buttons[1].onclick && buttons[1].onclick(); }, 0);
  }
  return node;
}
function codeAppend(html){ return mkNode(html); }
function mkDir(name, tree){
  const d = {
    name,
    tree,
    async isSameEntry(other){ return other === d; },
    async getDirectoryHandle(n, opts){
      if(!(n in tree)){ if(opts && opts.create) tree[n] = {}; else throw new Error('NotFound'); }
      return mkDir(n, tree[n]);
    },
    async getFileHandle(n, opts){
      if(!(n in tree)){ if(opts && opts.create) tree[n] = ''; else throw new Error('NotFound'); }
      return {
        async createWritable(){ return {async write(c){ tree[n] = c; }, async close(){}}; },
        async getFile(){ return {async text(){ return tree[n]; }}; },
      };
    },
  };
  return d;
}
"""


@unittest.skipUnless(shutil.which("node"), "node saknas")
class LocalFolderStateIsolationTests(unittest.TestCase):
    def _extract(self, names):
        with open(APP_JS, encoding="utf-8") as f:
            src = f.read()
        consts = []
        for pat in (
            r"^const localUndo = .*$",
            r"^const localAlways = .*$",
            r"^const LOCAL_BARE_GIT = .*$",
        ):
            m = re.search(pat, src, re.M)
            self.assertIsNotNone(m, f"missing pattern {pat}")
            consts.append(m.group(0))
        fns = [_function_body(src, n) for n in names]
        return "\n".join(consts + fns)

    def test_allow_always_does_not_leak_across_folder_switch_or_runs(self):
        code = MOCK_ENV + self._extract([
            "needsOkLocal", "askLocal", "closeLocalDir", "pickLocalDir"
        ]) + r"""
(async () => {
  localDir = mkDir('A', {'README.md': 'a'});
  const ok1 = await askLocal('edit', 'write:README.md', 'Write README.md', '');
  closeLocalDir();
  localDir = mkDir('B', {'README.md': 'b'});
  const ok2 = await askLocal('edit', 'write:README.md', 'Write README.md', '');
  // Testa även pickLocalDir
  window = { showDirectoryPicker: async () => mkDir('C', {'README.md': 'c'}) };
  await pickLocalDir();
  const ok3 = await askLocal('edit', 'write:README.md', 'Write README.md', '');
  console.log(JSON.stringify({ok1, ok2, ok3, dialogsShown}));
})();
"""
        out = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=15)
        self.assertEqual(out.returncode, 0, out.stderr)
        res = json.loads(out.stdout)
        self.assertEqual(res["dialogsShown"], 3, f"Allow always läckte över mappbyte: {res}")

    def test_undo_after_folder_switch_leaves_new_folder_untouched(self):
        code = MOCK_ENV + self._extract([
            "localWriteBlocked", "fsGetFile", "fsWrite", "renderApplied",
            "undoLocal", "closeLocalDir"
        ]) + r"""
(async () => {
  const treeA = {'app.py': 'A-new'};
  const treeB = {'app.py': 'B-orig'};
  const dirA = mkDir('A', treeA);
  const dirB = mkDir('B', treeB);
  localDir = dirA;
  renderApplied({path: 'app.py', diff: '', created: false, local: true, before: 'A-old'});
  // Byt mapp direkt (utan closeLocalDir) för att även testa skyddet i undoLocal
  localDir = dirB;
  await undoLocal('app.py', null);
  console.log(JSON.stringify({treeA, treeB, toasts}));
})();
"""
        out = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=15)
        self.assertEqual(out.returncode, 0, out.stderr)
        res = json.loads(out.stdout)
        self.assertEqual(res["treeB"]["app.py"], "B-orig", f"undoLocal skrev mapp A:s data in i mapp B: {res}")
        self.assertTrue(any(t["err"] for t in res["toasts"]), f"Saknar fel-toast: {res}")

    def test_apply_edit_local_after_folder_switch_leaves_new_folder_untouched(self):
        code = MOCK_ENV + self._extract([
            "localWriteBlocked", "fsGetFile", "fsWrite", "applyEditLocal"
        ]) + r"""
const nodes = {};
const document = { getElementById(id){ return nodes[id] || null; } };
(async () => {
  const treeA = {'app.py': 'A-orig'};
  const treeB = {'app.py': 'B-orig'};
  const dirA = mkDir('A', treeA);
  const dirB = mkDir('B', treeB);
  localDir = dirA;
  nodes['ed1'] = Object.assign(mkNode(''), { _edit: { path: 'app.py', content: 'A-edited', dir: dirA } });
  localDir = dirB;
  await applyEditLocal('ed1');
  console.log(JSON.stringify({treeA, treeB, toasts}));
})();
"""
        out = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=15)
        self.assertEqual(out.returncode, 0, out.stderr)
        res = json.loads(out.stdout)
        self.assertEqual(res["treeB"]["app.py"], "B-orig", f"applyEditLocal skrev in i mapp B: {res}")
        self.assertTrue(any(t["err"] for t in res["toasts"]), f"Saknar fel-toast: {res}")

    def test_run_agent_local_clears_local_always_and_pins_edit_dir(self):
        with open(APP_JS, encoding="utf-8") as f:
            src = f.read()
        body = _function_body(src, "runAgentLocal")
        self.assertIn("localAlways.clear()", body)
        self.assertIn("dir: localDir", body)


if __name__ == "__main__":
    unittest.main()
