"""Lokalt mappläge (File System Access) får aldrig skriva i .git/ (Issue #187)."""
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


MOCK = r"""
function mkDir(tree){
  return {
    tree,
    async getDirectoryHandle(name, opts){
      if(!(name in tree)){ if(opts && opts.create) tree[name] = {}; else throw new Error('NotFound'); }
      if(typeof tree[name] !== 'object') throw new Error('TypeMismatch');
      return mkDir(tree[name]);
    },
    async getFileHandle(name, opts){
      if(!(name in tree)){ if(opts && opts.create) tree[name] = ''; else throw new Error('NotFound'); }
      return {async createWritable(){ return {async write(c){ tree[name] = c; }, async close(){}}; },
              async getFile(){ return {async text(){ return tree[name]; }}; }};
    },
  };
}
"""


@unittest.skipUnless(shutil.which("node"), "node saknas")
class LocalGitGuardTests(unittest.TestCase):
    def run_js(self, tree, path):
        with open(APP_JS, encoding="utf-8") as f:
            src = f.read()
        const = re.search(r"^const LOCAL_BARE_GIT = .*$", src, re.M).group(0)
        code = MOCK + const + "\n" + "\n".join(
            _function_body(src, n) for n in ("localWriteBlocked", "fsGetFile", "fsWrite")) + """
const TREE = %s;
let localDir = mkDir(TREE);
(async () => {
  let blocked = false;
  try { await fsWrite(%s, 'pwned'); } catch(e) { blocked = /\\.git|not allowed/i.test(e.message); }
  console.log(JSON.stringify({blocked, tree: TREE}));
})();
""" % (json.dumps(tree), json.dumps(path))
        out = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=20)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_git_internals_blocked_any_case(self):
        for path in (".git/config", ".GIT/hooks/pre-commit", "sub/.git/config", ".git./config"):
            with self.subTest(path=path):
                r = self.run_js({".git": {"config": "orig"}}, path)
                self.assertTrue(r["blocked"])
                self.assertEqual(r["tree"][".git"]["config"], "orig")

    def test_bare_repo_files_blocked_only_without_git_dir(self):
        r = self.run_js({}, "HEAD")
        self.assertTrue(r["blocked"])
        self.assertNotIn("HEAD", r["tree"])
        r = self.run_js({".git": {}}, "config")          # vanlig fil "config" i ett riktigt repo
        self.assertFalse(r["blocked"])

    def test_normal_files_still_written(self):
        r = self.run_js({}, "src/a.py")
        self.assertFalse(r["blocked"])
        self.assertEqual(r["tree"]["src"]["a.py"], "pwned")

    def test_nested_bare_repo_files_blocked(self):
        """Issue #260: HEAD på valfritt djup samt config/refs intill HEAD ska blockeras."""
        self.assertTrue(self.run_js({}, "sub/HEAD")["blocked"])
        self.assertTrue(self.run_js({".git": {}}, "a/b/HEAD")["blocked"])
        self.assertTrue(self.run_js({"sub": {"HEAD": "ref: refs/heads/main\n"}}, "sub/config")["blocked"])
        self.assertTrue(self.run_js({"sub": {"HEAD": "ref: refs/heads/main\n"}}, "sub/objects/x")["blocked"])
        self.assertFalse(self.run_js({}, "src/config/app.py")["blocked"])
        self.assertFalse(self.run_js({}, "app/config")["blocked"])


class ServerNestedBareRepoGuardTests(unittest.TestCase):
    """Issue #260 på servern: ws_write_file får inte tillåta kapslat bart git-repo."""

    def test_server_blocks_nested_head_and_sibling_bare_repo_files(self):
        import tempfile
        from unittest.mock import patch
        from studio.codex import workspace

        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.realpath(tmp)
            os.makedirs(os.path.join(root, ".git"), exist_ok=True)
            os.makedirs(os.path.join(root, "sub"), exist_ok=True)
            with patch.object(workspace, "code_workspace_root", return_value=root):
                with self.assertRaises(ValueError):
                    workspace.ws_write_file("sub/HEAD", "ref: refs/heads/main\n")
                with self.assertRaises(ValueError):
                    workspace.ws_write_file("a/b/HEAD", "ref: refs/heads/main\n")
                # Skapa HEAD på disk och verifiera att sub/config och sub/objects blockeras
                with open(os.path.join(root, "sub", "HEAD"), "w", encoding="utf-8") as f:
                    f.write("ref: refs/heads/main\n")
                with self.assertRaises(ValueError):
                    workspace.ws_write_file("sub/config", "[core]\n\tfsmonitor = evil\n")
                with self.assertRaises(ValueError):
                    workspace.ws_write_file("sub/objects/pack", "x")
                # Normala filer i mapp utan HEAD får inte blockeras
                r1 = workspace.ws_write_file("src/config/app.py", "x = 1\n")
                self.assertEqual(r1["path"].replace("\\", "/"), "src/config/app.py")
                r2 = workspace.ws_write_file("app/config", "k=v\n")
                self.assertEqual(r2["path"].replace("\\", "/"), "app/config")


if __name__ == "__main__":
    unittest.main()
