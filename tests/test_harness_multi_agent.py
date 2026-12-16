"""Harnessen kör flera specialiserade agenter parallellt och slår ihop deras fynd."""
import json
import os
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from studio.harness import engine
from studio.harness.engine import VulnerabilityHarnessRunner


class _Concurrency:
    def __init__(self):
        self.lock = threading.Lock()
        self.now = 0
        self.peak = 0
        self.calls = []

    def enter(self, prompt, system):
        with self.lock:
            self.now += 1
            self.peak = max(self.peak, self.now)
            self.calls.append((prompt, system))
        time.sleep(0.05)
        with self.lock:
            self.now -= 1


class HuntingSquadTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        for i in range(4):
            with open(os.path.join(self.root, "api_%d.py" % i), "w") as f:
                f.write("def handler(req):\n    cursor.execute('SELECT ' + req.args['q'])\n")
        self.units = [{"unit_id": "unit-%d" % i, "path": "api_%d.py" % i,
                       "attack_class": "Injection & Input Validation", "priority": "high"} for i in range(4)]
        p = patch.object(engine, "agent_parallelism", return_value=4)
        p.start()
        self.addCleanup(p.stop)

    def _runner(self, profile):
        return VulnerabilityHarnessRunner(run_id="m", project="local", profile=profile, use_skills=False)

    def _hunt(self, profile, reply):
        conc = _Concurrency()

        def chat(prompt, system_prompt="", model=None, timeout=60):
            conc.enter(prompt, system_prompt)
            return reply(prompt, system_prompt), 10
        r = self._runner(profile)
        with patch.object(engine, "_llm_chat", side_effect=chat), patch.object(r, "_log"):
            cands = r._execute_vdh_hunting(self.root, self.units)
        return r, cands, conc

    def test_agents_per_unit_follow_profile_and_run_in_parallel(self):
        for profile, per_unit in (("quick", 1), ("standard", 2), ("deep", 4)):
            with self.subTest(profile=profile):
                r, _, conc = self._hunt(profile, lambda p, s: "[]")
                self.assertEqual(len(conc.calls), 4 * per_unit)
                self.assertGreater(conc.peak, 1, "agents did not run concurrently")
                self.assertEqual(r.tokens_used, 10 * 4 * per_unit)

    def test_each_agent_has_its_own_lens(self):
        _, _, conc = self._hunt("deep", lambda p, s: "[]")
        lenses = {s.split("AGENT ROLE:", 1)[1].split("\n", 1)[0].strip() for _, s in conc.calls}
        self.assertEqual(len(lenses), 4)

    def test_same_issue_from_two_agents_is_merged(self):
        finding = [{"title": "SQL injection in handler", "cwe": "CWE-89", "severity": "high", "line": 2,
                    "problem": "concatenated query", "poc": "q=' OR 1=1--"}]
        _, cands, _ = self._hunt("standard", lambda p, s: json.dumps(finding))
        self.assertEqual(len(cands), 4)                     # en per fil, inte två
        self.assertEqual(len(cands[0]["found_by"]), 2)
        self.assertEqual([c["id"] for c in cands], ["CAND-1", "CAND-2", "CAND-3", "CAND-4"])

    def test_different_issues_are_kept(self):
        def reply(p, s):
            if "authz" in s.lower() or "access control" in s.lower():
                return json.dumps([{"title": "Missing authorization check", "cwe": "CWE-862", "severity": "high",
                                    "line": 1, "problem": "no auth"}])
            return json.dumps([{"title": "SQL injection", "cwe": "CWE-89", "severity": "high",
                                "line": 2, "problem": "sqli"}])
        _, cands, _ = self._hunt("deep", reply)
        per_file = [c for c in cands if c["file"] == "api_0.py"]
        self.assertEqual(sorted(c["cwe"] for c in per_file), ["CWE-862", "CWE-89"])


class ValidationSquadTests(unittest.TestCase):
    def setUp(self):
        p = patch.object(engine, "agent_parallelism", return_value=4)
        p.start()
        self.addCleanup(p.stop)
        self.cands = [{"id": "CAND-%d" % i, "title": "SQL injection %d" % i, "cwe": "CWE-89",
                       "severity": "high", "file": ""} for i in range(4)]

    def _validate(self, profile, reply):
        conc = _Concurrency()

        def chat(prompt, system_prompt="", model=None, timeout=60):
            conc.enter(prompt, system_prompt)
            return reply(prompt, system_prompt), 5
        r = VulnerabilityHarnessRunner(run_id="v", project="local", profile=profile, use_skills=False)
        with patch.object(engine, "_llm_chat", side_effect=chat), patch.object(r, "_log"):
            confirmed, rejected = r._execute_vvs_validation(".", [dict(c) for c in self.cands])
        return confirmed, rejected, conc

    OK = json.dumps({"verdict": "confirmed", "calculated_confidence": 0.9, "direct_entrypoint": 0.9,
                     "no_sanitization_found": 0.9, "exploitation_feasibility": 0.9, "poc": "x"})
    NO = json.dumps({"verdict": "rejected", "calculated_confidence": 0.2})

    def test_validation_runs_in_parallel_and_keeps_order(self):
        confirmed, rejected, conc = self._validate("standard", lambda p, s: self.OK)
        self.assertEqual([c["id"] for c in confirmed], ["CAND-0", "CAND-1", "CAND-2", "CAND-3"])
        self.assertGreater(conc.peak, 1)

    def test_deep_requires_the_skeptic_to_agree(self):
        confirmed, rejected, conc = self._validate(
            "deep", lambda p, s: self.NO if "SKEPTIC" in s else self.OK)
        self.assertEqual(confirmed, [])
        self.assertEqual(len(rejected), 4)
        self.assertEqual(len(conc.calls), 8)
        self.assertIn("skeptic", rejected[0]["rejection_reason"].lower())

    def test_deep_confirms_when_both_agree(self):
        confirmed, _, _ = self._validate("deep", lambda p, s: self.OK)
        self.assertEqual(len(confirmed), 4)


if __name__ == "__main__":
    unittest.main()
