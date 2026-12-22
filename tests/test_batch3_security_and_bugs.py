"""TDD-tester för Batch 3: #216, #220, #221, #233, #262, #263, #268."""
import os
import unittest
from unittest.mock import patch

from studio.codex import commands, context, fixer
from studio.harness import mutation_ladders


class Batch3SecurityAndBugTests(unittest.TestCase):
    # #216: @argfile inside flag value must be rejected by allowlist
    def test_extra_args_rejects_at_argfile_in_flag_value(self):
        self.assertFalse(commands._extra_args_allowed("pytest", ["-k", "@args.txt"]))
        self.assertFalse(commands._extra_args_allowed("pytest", ["-k=@args.txt"]))

    # #262: safe_env must strip OLLAMA_STUDIO_SMTP_PASS
    def test_safe_env_strips_smtp_pass(self):
        with patch.dict(os.environ, {"OLLAMA_STUDIO_SMTP_PASS": "hunter2", "SAFE_VAR": "1"}):
            env = commands.safe_env()
        self.assertNotIn("OLLAMA_STUDIO_SMTP_PASS", env)
        self.assertEqual(env.get("SAFE_VAR"), "1")

    # #221: fixer _safe_repo_path must block .gitlab-ci.yml
    def test_fixer_blocks_gitlab_ci_yml(self):
        self.assertIsNone(fixer._safe_repo_path("/tmp/repo", ".gitlab-ci.yml"))
        self.assertIsNone(fixer._safe_repo_path("/tmp/repo", ".github/workflows/ci.yml"))

    # #233: prune_convo must keep the LATEST user question in multi-turn chats
    def test_prune_convo_keeps_latest_user_prompt(self):
        convo = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "OLD QUESTION " + ("x" * 200)},
            {"role": "assistant", "content": "old answer " + ("y" * 200)},
            {"role": "user", "content": "CURRENT TASK: fix bug 233"},
            {"role": "assistant", "content": "working on it"},
        ]
        pruned = context.prune_convo(convo, budget=120)
        texts = [m["content"] for m in pruned]
        self.assertIn("CURRENT TASK: fix bug 233", texts)

    # #268: mutation ladders match engine attack classes and avoid 1024*'A'
    def test_mutation_ladders_target_attack_classes_and_stay_compact(self):
        sql_ladder = mutation_ladders.get_mutation_ladder("Data Access & Injection")
        self.assertTrue(any("UNION" in p for _, p in sql_ladder))
        generic = mutation_ladders.get_mutation_ladder("Unknown Custom Class")
        self.assertTrue(all(len(p) <= 128 for _, p in generic))


if __name__ == "__main__":
    unittest.main()
