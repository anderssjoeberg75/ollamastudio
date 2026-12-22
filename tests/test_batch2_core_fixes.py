"""TDD-tester för Batch 2: #223, #225, #230, #240, #242, #256, #257, #267, #269."""
import os
import re
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from studio.codex import fixer, gitops, router
from studio.harness import engine, validation_gate


class Batch2CoreFixesTests(unittest.TestCase):
    # #223: evaluate_7question_gate must populate ALL 7 answers even when Q1 fails
    def test_gate_populates_all_answers_when_q1_and_q2_both_fail(self):
        cand = {
            "title": "Could theoretically leak",
            "problem": "This is a lint warning",
            "poc": "",
            "vvs_validation": {"direct_entrypoint": 0.0, "no_sanitization_found": 0.0},
        }
        ok, _, answers = validation_gate.evaluate_7question_gate(cand)
        self.assertFalse(ok)
        self.assertIn("Q2_realistic_preconditions", answers)
        self.assertFalse(answers["Q2_realistic_preconditions"])
        self.assertIn("Q5_not_stylistic", answers)
        self.assertFalse(answers["Q5_not_stylistic"])

    # #240: _extract_json strips unclosed <think> block
    def test_extract_json_strips_unclosed_think_tag(self):
        runner = engine.VulnerabilityHarnessRunner(run_id="t", project="local", use_skills=False)
        raw = '<think>thinking {"verdict": "confirmed", "calculated_confidence": 0.99}'
        self.assertIsNone(runner._extract_json(raw))

    # #242: git_status_info preserves first character of first modified file
    def test_git_status_info_preserves_first_char_of_modified_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["git", "init", "-q"], cwd=tmp, check=True)
            subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=tmp, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=tmp, check=True)
            f = os.path.join(tmp, "app.py")
            with open(f, "w", encoding="utf-8") as fh:
                fh.write("a = 1\n")
            subprocess.run(["git", "add", "app.py"], cwd=tmp, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=tmp, check=True)
            with open(f, "w", encoding="utf-8") as fh:
                fh.write("a = 2\n")
            with patch.object(gitops, "code_workspace_root", return_value=tmp):
                info = gitops.git_status_info()
            self.assertIn("app.py", info["files"])
            self.assertNotIn("pp.py", info["files"])

    # #257 & #225: router and _pick_ollama_model must skip llama-guard and embedding models
    def test_router_skips_guard_and_embedding_models(self):
        res = router.select_best_model_for_task(
            "fix auth bug",
            installed_models=["llama-guard3:8b", "nomic-embed-text:latest", "qwen2.5-coder:14b"],
            prefer_local=True,
        )
        self.assertEqual(res["model"], "qwen2.5-coder:14b")

    # #230: fixer code block extraction must not truncate at inner ```
    def test_fixer_extract_fenced_code_preserves_inner_backticks(self):
        inner = 'def f():\n    return "```python\\nhi\\n```"\n'
        raw = f"```python\n{inner}\n```"
        extracted = fixer._extract_fenced_code(raw)
        self.assertEqual(extracted, inner)

    # #256: fixer filename boundary matching must not match io.py inside studio.py
    def test_fixer_filename_boundary_does_not_match_substring(self):
        self.assertFalse(fixer._filename_mentioned("io.py", "Bug in studio.py line 10"))
        self.assertTrue(fixer._filename_mentioned("io.py", "Bug in utils/io.py line 10"))
        self.assertTrue(fixer._filename_mentioned("io.py", "Bug in `io.py` line 10"))

    # #267: VDH sanitizer must strip LLM-supplied chain / is_chained keys
    def test_vdh_strips_llm_chain_fields(self):
        items = engine._normalize_vdh_items([
            {"title": "Missing HSTS", "problem": "no hsts", "is_chained": True, "chain": "fake"}
        ])
        self.assertNotIn("is_chained", items[0])
        self.assertNotIn("chain", items[0])

    # #269: init_harness_db marks stale running rows as interrupted when no active runners exist
    def test_init_harness_db_clears_stale_running_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "test.db")
            with patch.object(engine.config, "DB_PATH", db), \
                 patch.dict(engine._active_runners, {}, clear=True):
                engine.init_harness_db()
                conn = sqlite3.connect(db)
                conn.execute(
                    "INSERT INTO vulnerability_harness_runs (run_id, project, status, stage) "
                    "VALUES ('vh-stale', 'p', 'running', 'vdh_hunting')"
                )
                conn.commit()
                conn.close()
                engine.init_harness_db()
                conn = sqlite3.connect(db)
                st = conn.execute("SELECT status FROM vulnerability_harness_runs WHERE run_id='vh-stale'").fetchone()[0]
                conn.close()
            self.assertEqual(st, "interrupted")


if __name__ == "__main__":
    unittest.main()
