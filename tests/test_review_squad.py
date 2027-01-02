"""Schemalagd kodgranskning: flera agenter granskar var sin del av repot parallellt."""
import os
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from studio import scheduler
from studio.config import code_workspace_root, workspace_override


def _tree(root, spec):
    for rel, n in spec.items():
        os.makedirs(os.path.join(root, rel), exist_ok=True)
        for i in range(n):
            with open(os.path.join(root, rel, "f%d.py" % i), "w") as f:
                f.write("x = 1\n")


class PartitionTests(unittest.TestCase):
    def test_partitions_cover_the_repo_and_are_balanced(self):
        root = tempfile.mkdtemp()
        _tree(root, {"api": 6, "web": 5, "db": 4, "cli": 3, "docs": 1})
        with open(os.path.join(root, "setup.py"), "w") as f:
            f.write("")
        parts = scheduler._partition_repo(root, 3)
        self.assertEqual(len(parts), 3)
        flat = sorted(p for part in parts for p in part)
        self.assertEqual(flat, sorted(["api", "web", "db", "cli", "docs", "setup.py"]))

    def test_single_big_directory_is_split_one_level_down(self):
        root = tempfile.mkdtemp()
        _tree(root, {"src/a": 5, "src/b": 5, "src/c": 5})
        parts = scheduler._partition_repo(root, 3)
        self.assertEqual(sorted(p for part in parts for p in part), ["src/a", "src/b", "src/c"])
        self.assertEqual(len(parts), 3)

    def test_never_more_parts_than_entries_and_skips_vendor_dirs(self):
        root = tempfile.mkdtemp()
        _tree(root, {"app": 2, "node_modules/x": 50, ".git": 3})
        parts = scheduler._partition_repo(root, 4)
        self.assertEqual(parts, [["app"]])

    def test_dotfiles_and_ci_config_are_assigned_to_some_agent(self):
        """Issue #226: dolda konfigurationsfiler som .github, .gitlab-ci.yml och .env* ska granskas."""
        root = tempfile.mkdtemp()
        _tree(root, {"src": 2, ".git": 3, "node_modules/pkg": 5})
        os.makedirs(os.path.join(root, ".github", "workflows"), exist_ok=True)
        for rel in (".github/workflows/ci.yml", ".gitlab-ci.yml", ".env.production", ".htaccess"):
            with open(os.path.join(root, rel), "w", encoding="utf-8") as f:
                f.write("x\n")
        parts = scheduler._partition_repo(root, 4)
        flat = {p for part in parts for p in part}
        self.assertIn(".github", flat)
        self.assertIn(".gitlab-ci.yml", flat)
        self.assertIn(".env.production", flat)
        self.assertIn(".htaccess", flat)
        self.assertNotIn(".git", flat)
        self.assertNotIn("node_modules", flat)


class ReviewSquadTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        _tree(self.root, {"api": 3, "web": 3, "db": 3})
        self.created = []
        p = patch.object(scheduler, "_create_repo_issue",
                         side_effect=lambda t, d="", labels=None, project_slug=None, provider="":
                         self.created.append(t) or (True, "url"))
        p.start()
        self.addCleanup(p.stop)
        p2 = patch.object(scheduler, "_list_repo_issues", return_value=[{"title": "Already reported in api/f0.py"}])
        p2.start()
        self.addCleanup(p2.stop)

    def test_agents_run_in_parallel_in_the_repo_with_their_own_scope(self):
        lock, state = threading.Lock(), {"now": 0, "peak": 0}
        seen = []

        def fake_pass(prompt, model, project, base_url=None, provider="", issue_sink=None, **kw):
            with lock:
                state["now"] += 1
                state["peak"] = max(state["peak"], state["now"])
                seen.append((code_workspace_root(), prompt))
            time.sleep(0.05)
            issue_sink.create(
                "SQL injection in api/f0.py",
                "Unsanitized query parameter in api/f0.py line 1 reaches cursor.execute.",
            )
            with lock:
                state["now"] -= 1
            return 0, None
        with workspace_override(self.root), \
             patch.object(scheduler, "_run_single_headless_pass", side_effect=fake_pass), \
             patch.object(scheduler, "agent_parallelism", return_value=3):
            count, errors = scheduler._run_review_squad("AUDIT", "m", "o/r", base_url="http://x", provider="github")
        self.assertGreater(state["peak"], 1)
        self.assertEqual(len(seen), 3)
        self.assertTrue(all(os.path.realpath(ws) == os.path.realpath(self.root) for ws, _ in seen))
        scopes = [p.split("ASSIGNED SCOPE", 1)[1] for _, p in seen]
        self.assertEqual(len(set(scopes)), 3)
        self.assertEqual(self.created, ["SQL injection in api/f0.py"])   # en issue, inte tre
        self.assertEqual(count, 1)
        self.assertEqual(errors, [])

    def test_existing_open_issue_is_not_duplicated(self):
        def fake_pass(prompt, model, project, base_url=None, provider="", issue_sink=None, **kw):
            issue_sink.create("already reported in api/f0.py", "Unsanitized user input in api/f0.py line 1 reaches sink.")
            return 0, None
        with workspace_override(self.root), \
             patch.object(scheduler, "_run_single_headless_pass", side_effect=fake_pass), \
             patch.object(scheduler, "agent_parallelism", return_value=2):
            count, _ = scheduler._run_review_squad("AUDIT", "m", "o/r", provider="github")
        self.assertEqual(self.created, [])
        self.assertEqual(count, 0)

    def test_same_kind_of_finding_in_different_files_is_not_a_duplicate(self):
        """Issue #227: fynd i olika filer får inte kastas som dubbletter pga ≥0.9 titellikhet."""
        sink = scheduler._IssueSink("o/r", "github")
        ok1, _ = sink.create(
            "[SEC-1] Missing input validation in api/users.py",
            "User request payload in api/users.py line 12 is passed directly to handler without validation.",
        )
        ok2, _ = sink.create(
            "[SEC-2] Missing input validation in api/items.py",
            "Item request payload in api/items.py line 18 is passed directly to handler without validation.",
        )
        self.assertTrue(ok1)
        self.assertTrue(ok2)
        self.assertEqual(len(self.created), 2)

    def test_identical_title_is_still_deduplicated(self):
        """Issue #227: identiska fynd i samma fil ska fortfarande dedupliceras."""
        sink = scheduler._IssueSink("o/r", "github")
        ok1, _ = sink.create(
            "[SEC-1] SQL injection in api/users.py",
            "Unsanitized user_id parameter in api/users.py line 10 is concatenated into SQL.",
        )
        ok2, _ = sink.create(
            "[SEC-2] SQL injection in api/users.py",
            "Unsanitized user_id parameter in api/users.py line 10 is concatenated into SQL query.",
        )
        self.assertTrue(ok1)
        self.assertFalse(ok2)
        self.assertEqual(len(self.created), 1)

    def test_sink_refuses_to_create_when_listing_fails(self):
        """Issue #259: misslyckas issue-listningen får _IssueSink aldrig publicera nya issues."""
        with patch.object(scheduler, "_list_repo_issues", side_effect=RuntimeError("HTTP 403")):
            sink = scheduler._IssueSink("o/r", "github")
            ok, msg = sink.create(
                "[SEC-1] SQL injection in db.py",
                "Unsanitized parameter in db.py line 14 is formatted into SQL string.",
            )
        self.assertFalse(ok)
        self.assertEqual(self.created, [])
        self.assertIn("failed", msg.lower())

    def test_sink_checks_closed_issues_too(self):
        """Issue #259: _IssueSink ska lista state='all' så stängda fynd inte skapas om."""
        calls = []
        with patch.object(scheduler, "_list_repo_issues",
                          side_effect=lambda **kw: calls.append(kw) or [
                              {"title": "[SEC-1] SQL injection in db.py", "state": "closed"}
                          ]):
            sink = scheduler._IssueSink("o/r", "github")
            ok, _ = sink.create(
                "[SEC-1] SQL injection in db.py",
                "Unsanitized parameter in db.py line 14 is formatted into SQL string.",
            )
        self.assertFalse(ok)
        self.assertEqual(self.created, [])
        self.assertEqual(calls[0].get("state"), "all")
        self.assertTrue(calls[0].get("raise_on_error"))

    def test_agent_errors_are_collected(self):
        def fake_pass(prompt, model, project, base_url=None, provider="", issue_sink=None, **kw):
            return 0, "model timeout"
        with workspace_override(self.root), \
             patch.object(scheduler, "_run_single_headless_pass", side_effect=fake_pass), \
             patch.object(scheduler, "agent_parallelism", return_value=2):
            _, errors = scheduler._run_review_squad("AUDIT", "m", "o/r", provider="github")
        self.assertEqual(len(errors), 2)

    def test_headless_pass_routes_issues_through_the_sink(self):
        sink = scheduler._IssueSink("o/r", "github")
        reply = {"message": {"content": 'TOOL create_issue {"title": "Broken auth in auth.py", "description": "Missing token verification in auth.py line 20 allows unauthenticated access."}'}}
        done = {"message": {"content": "Done."}}
        import json
        from unittest.mock import MagicMock
        resps = []
        for body in (reply, done):
            r = MagicMock()
            r.__enter__.return_value.read.return_value = json.dumps(body).encode()
            resps.append(r)
        with tempfile.TemporaryDirectory() as ws, workspace_override(ws), \
             patch("studio.llama_bridge.detect_backend_type", return_value="ollama"), \
             patch.object(scheduler.urllib.request, "urlopen", side_effect=resps):
            scheduler._run_single_headless_pass("audit", "llama3", "o/r", base_url="http://x",
                                                provider="github", issue_sink=sink)
        self.assertEqual(self.created, ["Broken auth in auth.py"])
        self.assertEqual(sink.count, 1)


if __name__ == "__main__":
    unittest.main()


class IssueFilterRegressionTests(unittest.TestCase):
    """TDD-tester för #327, #328, #331 och #332."""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.created = []

        def fake_create(title, description="", labels=None, project_slug=None, provider=""):
            self.created.append({"title": title, "description": description, "labels": labels})
            return True, "https://example.test/issues/1"

        p1 = patch.object(scheduler, "_create_repo_issue", side_effect=fake_create)
        p2 = patch.object(scheduler, "_list_repo_issues", return_value=[])
        p1.start()
        p2.start()
        self.addCleanup(p1.stop)
        self.addCleanup(p2.stop)

    # --- #331: Tomma eller mall-tomma beskrivningar, saknad fil och rätt standardetikett ---
    def test_sink_rejects_empty_and_template_only_descriptions_and_missing_file(self):
        with workspace_override(self.root):
            sink = scheduler._IssueSink("o/r", "github")
            ok1, msg1 = sink.create("[PONYTAIL-1] Remove print statements in app.py", "")
            self.assertFalse(ok1)
            self.assertIn("description", msg1.lower())

            template_only = (
                "**Title:** [SEC-1] Something in app.py\n"
                "**Description:**\n"
                "### Location & Affected code\n"
                "### Problem & Security risk\n"
            )
            ok2, msg2 = sink.create("[SEC-1] Something in app.py", template_only)
            self.assertFalse(ok2)
            self.assertIn("description", msg2.lower())

            ok3, msg3 = sink.create(
                "[SEC-1] Potential SQL Injection Vulnerability in Database Queries",
                "User input is concatenated directly into SQL statements without parameterization.",
            )
            self.assertFalse(ok3)
            self.assertIn("file", msg3.lower())
            self.assertEqual(self.created, [])

    def test_ponytail_default_labels_are_refactor_ponytail_not_security(self):
        import json
        from unittest.mock import MagicMock

        app_py = os.path.join(self.root, "app.py")
        with open(app_py, "w", encoding="utf-8") as fh:
            fh.write("def run():\n    dead_val = 42\n    return 1\n")

        sink = scheduler._IssueSink("o/r", "github")
        call_payload = {
            "title": "[PONYTAIL-1] Remove unused variable dead_val in app.py",
            "description": "File: app.py, Line: 2. Local variable `dead_val` is assigned 42 and never read.",
        }
        reply = {"message": {"content": "TOOL create_issue " + json.dumps(call_payload)}}
        done = {"message": {"content": "Done."}}
        resps = []
        for body in (reply, done):
            r = MagicMock()
            r.__enter__.return_value.read.return_value = json.dumps(body).encode()
            resps.append(r)

        with workspace_override(self.root), \
             patch("studio.llama_bridge.detect_backend_type", return_value="ollama"), \
             patch.object(scheduler.urllib.request, "urlopen", side_effect=resps):
            scheduler._run_single_headless_pass(
                "audit", "llama3", "o/r", base_url="http://x", provider="github", issue_sink=sink
            )
        self.assertEqual(len(self.created), 1)
        self.assertIn("ponytail", self.created[0]["labels"])
        self.assertIn("refactor", self.created[0]["labels"])
        self.assertNotIn("security", self.created[0]["labels"])

    # --- #327: Ordträffar på TODO/FIXME/deprecated ---
    def test_ponytail_rejects_todo_substring_in_word(self):
        os.makedirs(os.path.join(self.root, "locales"), exist_ok=True)
        with open(os.path.join(self.root, "locales", "pl.json"), "w", encoding="utf-8") as fh:
            fh.write('{"section": "Metodologia badań"}\n')
        with workspace_override(self.root):
            sink = scheduler._IssueSink("o/r", "github")
            ok, msg = sink.create(
                "[PONYTAIL-1] Remove TODO comment in locales/pl.json",
                "File: locales/pl.json, Line: 1. Found unresolved TODO marker in translation string.",
            )
        self.assertFalse(ok)
        self.assertIn("keyword match", msg.lower())

    def test_ponytail_rejects_todo_fixme_in_prose_and_regex(self):
        with open(os.path.join(self.root, "checklist.md"), "w", encoding="utf-8") as fh:
            fh.write("Check the codebase for unresolved TODO and FIXME comments before release.\n")
        with open(os.path.join(self.root, "evaluate.py"), "w", encoding="utf-8") as fh:
            fh.write('PATTERNS = [(r"(?i)(TODO|FIXME|HACK)", "Unresolved TODO/FIXME")]\n')
        with workspace_override(self.root):
            sink = scheduler._IssueSink("o/r", "github")
            ok1, _ = sink.create(
                "[PONYTAIL-1] Remove TODO/FIXME note in checklist.md",
                "File: checklist.md, Line: 1. Remove stale TODO/FIXME text from checklist.",
            )
            ok2, _ = sink.create(
                "[PONYTAIL-2] Remove unused TODO comment in evaluate.py",
                "File: evaluate.py, Line: 1. The TODO pattern adds unnecessary complexity and can be removed.",
            )
        self.assertFalse(ok1)
        self.assertFalse(ok2)

    def test_ponytail_rejects_deprecated_in_test_name_and_error_handling(self):
        os.makedirs(os.path.join(self.root, "tests"), exist_ok=True)
        with open(os.path.join(self.root, "tests", "test_api.py"), "w", encoding="utf-8") as fh:
            fh.write(
                "def test_deprecated_v1_route_is_gone():\n"
                '    """Verify deprecated endpoint was removed."""\n'
                "    assert True\n"
            )
        with open(os.path.join(self.root, "client.py"), "w", encoding="utf-8") as fh:
            fh.write(
                "def handle_error(err_msg):\n"
                '    if "was deprecated" in err_msg.lower():\n'
                '        return "Please switch to the current model."\n'
                "    return err_msg\n"
            )
        with workspace_override(self.root):
            sink = scheduler._IssueSink("o/r", "github")
            ok1, _ = sink.create(
                "[PONYTAIL-1] Remove deprecated code in tests/test_api.py",
                "File: tests/test_api.py, Line: 1. Deprecated code found in test_deprecated_v1_route_is_gone.",
            )
            ok2, _ = sink.create(
                "[PONYTAIL-2] Remove deprecated model handling in client.py",
                "File: client.py, Line: 2. Contains deprecated model fallback that should be deleted.",
            )
        self.assertFalse(ok1)
        self.assertFalse(ok2)

    def test_ponytail_allows_real_todo_code_comment(self):
        with open(os.path.join(self.root, "worker.py"), "w", encoding="utf-8") as fh:
            fh.write("def run():\n    # TODO: remove this obsolete shim\n    return 1\n")
        with workspace_override(self.root):
            sink = scheduler._IssueSink("o/r", "github")
            ok, _ = sink.create(
                "[PONYTAIL-1] Remove obsolete TODO shim comment in worker.py",
                "File: worker.py, Line: 2. Obsolete `# TODO: remove this obsolete shim` comment left in worker.py.",
            )
        self.assertTrue(ok)
        self.assertEqual(len(self.created), 1)

    # --- #328: Säkerhetsfynd i testfiler, rena importer och motsägelsefull klass ---
    def test_security_rejects_test_file_finding_and_bare_import_and_class_mismatch(self):
        os.makedirs(os.path.join(self.root, "tests"), exist_ok=True)
        with open(os.path.join(self.root, "tests", "test_net.py"), "w", encoding="utf-8") as fh:
            fh.write("import os\nfrom app import fetch\ndef test_fetch():\n    fetch('http://example.invalid')\n")
        with open(os.path.join(self.root, "service.py"), "w", encoding="utf-8") as fh:
            fh.write("import os\nimport urllib.request\ndef fetch(url):\n    return urllib.request.urlopen(url)\n")

        with workspace_override(self.root):
            sink = scheduler._IssueSink("o/r", "github")
            # 1. Testfil -> avvisas
            ok_test, _ = sink.create(
                "[SEC-1] Potential SSRF vulnerability in tests/test_net.py",
                "File: tests/test_net.py, Line: 4. The test calls fetch('http://example.invalid') without URL validation.",
            )
            self.assertFalse(ok_test)

            # 2. Ren modulimport i produktionsfil -> avvisas
            ok_imp, _ = sink.create(
                "[SEC-2] Potential SSRF vulnerability in service.py",
                "File: service.py, Line: 1. The file imports the os module (`import os`), creating security risk.",
            )
            self.assertFalse(ok_imp)

            # 3. Klass matchar inte beskrivningen (SSRF i titel, kommandokörning i text) -> avvisas
            ok_mis, _ = sink.create(
                "[SEC-3] Potential SSRF vulnerability in service.py",
                "File: service.py, Line: 2. Allows an attacker to execute arbitrary system commands on the host OS.",
            )
            self.assertFalse(ok_mis)

            # 4. Riktig hemlighet i en testfil -> SKA gå igenom
            fake_secret = "sk_live_" + "9f8e7d6c5b4a3210fedcba987654"
            with open(os.path.join(self.root, "tests", "test_net.py"), "a", encoding="utf-8") as fh:
                fh.write(f'API_KEY = "{fake_secret}"\n')
            ok_sec_in_test, _ = sink.create(
                "[SEC-4] Hardcoded live API key in tests/test_net.py",
                f"File: tests/test_net.py, Line: 5. A real live secret `{fake_secret}` is committed in the test file.",
            )
            self.assertTrue(ok_sec_in_test)

            # 5. Riktigt SSRF-fynd i produktionsfil -> SKA gå igenom
            ok_prod, _ = sink.create(
                "[SEC-5] Potential SSRF vulnerability in service.py",
                "File: service.py, Line: 4. Untrusted `url` parameter from HTTP request flows directly to `urllib.request.urlopen(url)` without host validation.",
            )
            self.assertTrue(ok_prod)
            self.assertEqual(len(self.created), 2)

    # --- #332: Oanvänd variabel som faktiskt läses, samt identiska Before/After-kodblock ---
    def test_ponytail_rejects_used_variable_claimed_unused_and_identical_before_after(self):
        with open(os.path.join(self.root, "jobs.py"), "w", encoding="utf-8") as fh:
            fh.write(
                "def process(items):\n"
                "    todo = []\n"
                "    for x in items:\n"
                "        todo.append(x)\n"
                "    for t in todo:\n"
                "        fetch_data(t)\n"
                "    return bool(todo)\n"
                "\n"
                "def helper():\n"
                "    truly_unused = 99\n"
                "    return 7\n"
            )

        with workspace_override(self.root):
            sink = scheduler._IssueSink("o/r", "github")
            # 1. "unused variable" för `todo` som läses i filen -> avvisas
            ok_used, _ = sink.create(
                "[PONYTAIL-1] Remove unused variable `todo` in jobs.py",
                "File: jobs.py, Line: 2. The list `todo` is created but never used; replace it with a counter.",
            )
            self.assertFalse(ok_used)

            # 2. Identiska Before/After-kodblock -> avvisas
            same_block = (
                "File: jobs.py, Line: 1.\n\n"
                "Before:\n```python\ndef process(items):\n    return len(items)\n```\n\n"
                "After:\n```python\ndef process(items):\n    return  len(items)\n```\n"
            )
            ok_same, _ = sink.create(
                "[PONYTAIL-2] Simplify process function in jobs.py",
                same_block,
            )
            self.assertFalse(ok_same)

            # 3. Verkligt oanvänd lokal variabel -> SKA gå igenom
            ok_real, _ = sink.create(
                "[PONYTAIL-3] Remove unused variable `truly_unused` in jobs.py",
                "File: jobs.py, Line: 10. Local variable `truly_unused` is assigned 99 in `helper()` and never read.",
            )
            self.assertTrue(ok_real)
            self.assertEqual(len(self.created), 1)

            # 4. Förslag som i tysthet tar bort anrop med sidoeffekter (fetch_data) -> avvisas
            silent_drop = (
                "File: jobs.py, Line: 2. Simplify loop to a counter.\n\n"
                "Before:\n```python\ntasks = [x for x in items]\nfor t in tasks:\n    fetch_data(t)\nreturn len(tasks)\n```\n\n"
                "After:\n```python\nreturn len(items)\n```\n"
            )
            ok_drop, _ = sink.create(
                "[PONYTAIL-4] Simplify tasks counter in jobs.py",
                silent_drop,
            )
            self.assertFalse(ok_drop)
            self.assertEqual(len(self.created), 1)


class AgentParallelismSettingTests(unittest.TestCase):
    def test_value_is_clamped_and_defaults_to_four(self):
        import studio.config as config
        for raw, want in (("", 4), ("3", 3), ("0", 1), ("50", 8), ("many", 4)):
            with self.subTest(raw=raw), patch.object(config, "setting_str", return_value=raw):
                self.assertEqual(config.agent_parallelism(), want)

    def test_backend_aware_default_parallelism_when_unconfigured(self):
        import studio.config as config
        with patch.object(config, "_settings_db", {}), \
             patch.dict(os.environ, {}, clear=False):
            os.environ.pop("OLLAMA_STUDIO_AGENTS", None)
            self.assertEqual(config.agent_parallelism(backend_kind="ollama", num_backends=1), 1)
            self.assertEqual(config.agent_parallelism(backend_kind="ollama", num_backends=2), 2)
            self.assertEqual(config.agent_parallelism(backend_kind="llama_server", num_backends=1), 2)
            self.assertEqual(config.agent_parallelism(backend_kind="cloud", num_backends=1), 4)
        with patch.object(config, "_settings_db", {"agent_parallelism": "6"}):
            self.assertEqual(config.agent_parallelism(backend_kind="ollama", num_backends=1), 6)


class Issue209ReviewEnhancementsTests(unittest.TestCase):
    """TDD-tester för #209 sektion 4: storleksviktad partitionering, CWE+fil-dedupe och sammanhållande pass."""

    def test_partition_balances_large_monolith_file_against_many_small_files(self):
        with tempfile.TemporaryDirectory() as root:
            with open(os.path.join(root, "monolith.py"), "w", encoding="utf-8") as fh:
                fh.write("x = 1\n" * 12000)  # ~72 KB
            for i in range(8):
                with open(os.path.join(root, f"small_{i}.py"), "w", encoding="utf-8") as fh:
                    fh.write("y = 2\n")
            parts = scheduler._partition_repo(root, 2)
            self.assertEqual(len(parts), 2)
            mono_bin = next(p for p in parts if "monolith.py" in p)
            other_bin = next(p for p in parts if "monolith.py" not in p)
            self.assertEqual(mono_bin, ["monolith.py"])
            self.assertEqual(len(other_bin), 8)

    def test_issue_sink_deduplicates_same_file_and_cwe_with_different_wording(self):
        created = []
        with tempfile.TemporaryDirectory() as root, workspace_override(root), \
             patch.object(scheduler, "_list_repo_issues", return_value=[]), \
             patch.object(scheduler, "_create_repo_issue",
                          side_effect=lambda t, d="", **kw: created.append(t) or (True, "url")):
            sink = scheduler._IssueSink("o/r", "github")
            ok1, _ = sink.create(
                "[SEC-1] Unparameterized SQL query in db/users.py",
                "File: db/users.py, Line: 18 (CWE-89). User input flows directly to cursor.execute.",
            )
            ok2, _ = sink.create(
                "[SEC-2] Database filter concatenation allows injection in db/users.py",
                "File: db/users.py, Line: 21. Classification: CWE-89. Filter string concatenated into SELECT.",
            )
            ok3, _ = sink.create(
                "[SEC-3] Path traversal when exporting avatar in db/users.py",
                "File: db/users.py, Line: 55 (CWE-22). Untrusted filename joined without realpath jail.",
            )
        self.assertTrue(ok1)
        self.assertFalse(ok2)
        self.assertTrue(ok3)
        self.assertEqual(len(created), 2)

    def test_review_squad_runs_cross_partition_synthesis_when_summaries_returned(self):
        with tempfile.TemporaryDirectory() as root, workspace_override(root):
            _tree(root, {"web": 2, "db": 2})
            prompts = []

            def fake_pass(prompt, model, project, base_url=None, provider="", issue_sink=None, **kw):
                prompts.append(prompt)
                if "CROSS-PARTITION" in prompt:
                    return 0, None, "No cross-boundary issues."
                return 0, None, "Summary: web/f0.py passes raw user_id to db/f0.py."

            with patch.object(scheduler, "_list_repo_issues", return_value=[]), \
                 patch.object(scheduler, "_create_repo_issue", return_value=(True, "url")), \
                 patch.object(scheduler, "_run_single_headless_pass", side_effect=fake_pass), \
                 patch.object(scheduler, "agent_parallelism", return_value=2):
                scheduler._run_review_squad("AUDIT", "m", "o/r", provider="github")
            self.assertEqual(len(prompts), 3)
            self.assertTrue(any("CROSS-PARTITION" in p for p in prompts))

    def test_reviewer_hardening_symlinks_indentation_shadowing_and_distinct_lines_cwe(self):
        with tempfile.TemporaryDirectory() as outside, tempfile.TemporaryDirectory() as root:
            secret_outside = os.path.join(outside, "outside.py")
            with open(secret_outside, "w", encoding="utf-8") as fh:
                fh.write("lonely_helper()\n")
            with open(os.path.join(root, "mod.py"), "w", encoding="utf-8") as fh:
                fh.write(
                    "def lonely_helper():\n    return 1\n\n"
                    "def outer():\n"
                    "    shadowed = 10\n"
                    "    def inner():\n"
                    "        shadowed = 20\n"
                    "        return shadowed\n"
                    "    return inner()\n"
                )
            os.symlink(secret_outside, os.path.join(root, "leak_link.py"))
            with open(os.path.join(root, "bad_indent.py"), "w", encoding="utf-8") as fh:
                fh.write("def f():\n    x = 1\n  y = 2  # TODO: fix broken indent\n")
            with open(os.path.join(root, "ops.py"), "w", encoding="utf-8") as fh:
                fh.write("import os\ndef wipe(p):\n    os.remove(p)\n")

            created = []
            with workspace_override(root), \
                 patch.object(scheduler, "_list_repo_issues", return_value=[]), \
                 patch.object(scheduler, "_create_repo_issue",
                              side_effect=lambda t, d="", **kw: created.append(t) or (True, "url")):
                sink = scheduler._IssueSink("o/r", "github")

                # 1. Symlänk utanför arbetsytan får ALDRIG läsas vid cross-file unused-sökning
                ok_sym, _ = sink.create(
                    "[PONYTAIL-1] Remove unused function `lonely_helper` in mod.py",
                    "File: mod.py, Line: 1. Function `lonely_helper` is defined and never called anywhere in the workspace.",
                )
                self.assertTrue(ok_sym)

                # 2. Yttre variabel `shadowed` som bara skuggas av inre lokal variabel är fortfarande oanvänd
                ok_shad, _ = sink.create(
                    "[PONYTAIL-2] Remove unused outer variable `shadowed` in mod.py",
                    "File: mod.py, Line: 5. Outer variable `shadowed` in `outer()` is shadowed by `inner()` and never read.",
                )
                self.assertTrue(ok_shad)

                # 3. IndentationError i Python-fil får inte krascha _IssueSink.create
                ok_ind, _ = sink.create(
                    "[PONYTAIL-3] Remove TODO in bad_indent.py",
                    "File: bad_indent.py, Line: 3. Broken file comment.",
                )
                self.assertIsInstance(ok_ind, bool)

                # 4. 'imports os' + verklig sink `os.remove(user_path)` får INTE avvisas som ren import
                ok_os, _ = sink.create(
                    "[SEC-1] Arbitrary file deletion in ops.py",
                    "File: ops.py, Line: 3. The module imports os and passes untrusted `p` directly to `os.remove(p)`.",
                )
                self.assertTrue(ok_os)

                # 5. Två skilda SQLi på helt olika rader (rad 15 vs rad 180) i samma fil får INTE tyst slås ihop
                ok_l1, _ = sink.create(
                    "[SEC-2] SQL injection in login query in db/auth.py",
                    "File: db/auth.py, Line: 15 (CWE-89). Unsanitized username concatenated in login().",
                )
                ok_l2, _ = sink.create(
                    "[SEC-3] SQL injection in audit export in db/auth.py",
                    "File: db/auth.py, Line: 180 (CWE-89). Unsanitized sort column concatenated in export_audit().",
                )
                self.assertTrue(ok_l1)
                self.assertTrue(ok_l2)
