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

    def test_deep_skeptic_can_be_disabled(self):
        conc = _Concurrency()

        def chat(prompt, system_prompt="", model=None, timeout=60):
            conc.enter(prompt, system_prompt)
            return (self.NO if "SKEPTIC" in system_prompt else self.OK), 5

        r = VulnerabilityHarnessRunner(
            run_id="v-noskep", project="local", profile="deep", use_skills=False, use_skeptic=False
        )
        with patch.object(engine, "_llm_chat", side_effect=chat), patch.object(r, "_log"):
            confirmed, rejected = r._execute_vvs_validation(".", [dict(c) for c in self.cands])
        self.assertEqual(len(confirmed), 4)
        self.assertEqual(rejected, [])
        self.assertEqual(len(conc.calls), 4)


class Issue209CalibrationAndRobustnessTests(unittest.TestCase):
    """TDD-tester för #209: backoff vid 429, _same_finding, budgettak, estimat, found_by i REPORT.md och DB-throttling."""

    def test_same_finding_merges_same_cwe_within_12_lines_and_keeps_distinct_cwes_apart(self):
        a = {"title": "[SEC-1] SQL injection in login", "cwe": "CWE-89", "line": 10}
        b = {"title": "[SEC-4] Tainted SQL query in login handler", "cwe": "CWE-89", "line": 20}
        c = {"title": "[SEC-2] Reflected XSS in login", "cwe": "CWE-79", "line": 12}
        self.assertTrue(engine._same_finding(a, b))
        self.assertFalse(engine._same_finding(a, c))

    def test_llm_chat_retries_on_http_429_with_backoff(self):
        import io
        import urllib.error
        from unittest.mock import MagicMock

        attempts = {"n": 0}

        def fake_urlopen(req, timeout=60):
            attempts["n"] += 1
            if attempts["n"] < 3:
                hdrs = {"Retry-After": "0.01"}
                raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", hdrs, io.BytesIO(b"rate limit"))
            resp = MagicMock()
            resp.__enter__.return_value.read.return_value = json.dumps({
                "choices": [{"message": {"content": "[]"}}],
                "usage": {"total_tokens": 42},
            }).encode("utf-8")
            return resp

        with patch("studio.omniroute_bridge.omniroute_enabled", return_value=True), \
             patch("studio.omniroute_bridge.api_base", return_value="https://omni.example/v1"), \
             patch("studio.omniroute_bridge._headers", return_value={"Authorization": "Bearer k"}), \
             patch("urllib.request.urlopen", side_effect=fake_urlopen):
            text, tok = engine._llm_chat("hunt", system_prompt="sys", model="auto/best-coding")
        self.assertEqual(attempts["n"], 3)
        self.assertEqual((text, tok), ("[]", 42))

    def test_estimate_harness_run_scales_with_profile_and_skeptic(self):
        q = engine.estimate_harness_run("quick")
        s = engine.estimate_harness_run("standard")
        d = engine.estimate_harness_run("deep", use_skeptic=True)
        d_no = engine.estimate_harness_run("deep", use_skeptic=False)
        self.assertLess(q["estimated_calls"], s["estimated_calls"])
        self.assertLess(s["estimated_calls"], d["estimated_calls"])
        self.assertLess(d_no["estimated_calls"], d["estimated_calls"])
        self.assertGreater(d["estimated_tokens"], q["estimated_tokens"])

    def test_token_and_step_budget_stops_run_gracefully(self):
        with tempfile.TemporaryDirectory() as root:
            for i in range(6):
                with open(os.path.join(root, f"route_{i}.py"), "w", encoding="utf-8") as fh:
                    fh.write("def h(x):\n    return x\n")
            units = [
                {"unit_id": f"unit-{i}", "path": f"route_{i}.py", "attack_class": "Injection", "priority": "high"}
                for i in range(6)
            ]
            calls = {"n": 0}

            def fake_chat(*a, **kw):
                calls["n"] += 1
                return "[]", 500

            r = VulnerabilityHarnessRunner(
                run_id="t-budget", project="local", profile="quick",
                use_skills=False, max_tokens=1000, max_steps=2,
            )
            with patch.object(engine, "agent_parallelism", return_value=1), \
                 patch.object(engine, "_llm_chat", side_effect=fake_chat), \
                 patch.object(r, "_sync_db"):
                r._execute_vdh_hunting(root, units)
            self.assertLessEqual(calls["n"], 2)
            self.assertTrue(r.budget_reached)

    def test_report_includes_found_by_agents_and_log_throttles_db_writes(self):
        from studio import config
        with tempfile.TemporaryDirectory() as tmp:
            orig_db = config.DB_PATH
            config.DB_PATH = os.path.join(tmp, "h.db")
            try:
                config.db_init()
                engine.init_harness_db()
                r = VulnerabilityHarnessRunner(run_id="t-rep209", project="owner/repo", use_skills=False)
                r.confirmed = [{
                    "id": "CAND-1",
                    "title": "[SEC-1] SQL injection in users.py",
                    "cwe": "CWE-89 (SQL Injection)",
                    "severity": "high",
                    "file": "users.py",
                    "line": 14,
                    "found_by": ["assigned attack class: Injection", "injection & taint specialist"],
                    "problem": "Unsanitized user id concatenated into SQL.",
                    "attack_vector": "GET /users?id=1'",
                    "poc": "curl 'http://localhost/users?id=1%27'",
                    "fix": "Use parameterized query.",
                    "cvss": {"score": 8.6, "vector": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:N/A:N"},
                    "vvs_validation": {"calculated_confidence": 0.91},
                }]
                r._save_artifacts(tmp)
                from studio.harness.artifacts import artifact_dir
                with open(os.path.join(artifact_dir(tmp, create=False), "REPORT.md"), encoding="utf-8") as rfh:
                    rep = rfh.read()
                self.assertIn("injection & taint specialist", rep)
                self.assertIn("Found By", rep)

                # Burst av 15 _log-anrop ska throttla _sync_db till betydligt färre faktiska SQLite-skrivningar
                writes = {"n": 0}
                orig_connect = engine.sqlite3.connect

                def counting_connect(*a, **kw):
                    writes["n"] += 1
                    return orig_connect(*a, **kw)

                with patch.object(engine.sqlite3, "connect", side_effect=counting_connect):
                    for idx in range(15):
                        r._log(f"parallel log line {idx}", role="taint")
                    r._sync_db(force=True)
                self.assertLess(writes["n"], 6)
                self.assertTrue(any("[taint]" in ln for ln in r.log_lines))
            finally:
                config.DB_PATH = orig_db

    def test_skeptic_consensus_not_bypassed_when_budget_hits_after_first_validator(self):
        r = VulnerabilityHarnessRunner(
            run_id="t-skep-cap", project="local", profile="deep",
            use_skills=False, use_skeptic=True, max_steps=1,
        )
        ok_reply = json.dumps({
            "verdict": "confirmed", "calculated_confidence": 0.92,
            "direct_entrypoint": 0.9, "no_sanitization_found": 0.9,
            "exploitation_feasibility": 0.9, "poc": "GET /x",
        })
        cands = [{"id": "CAND-1", "title": "SQL injection", "cwe": "CWE-89", "problem": "sql query", "file": ""}]
        with patch.object(engine, "_llm_chat", return_value=(ok_reply, 10)), patch.object(r, "_sync_db"):
            confirmed, rejected = r._execute_vvs_validation(".", cands)
        self.assertEqual(confirmed, [])
        self.assertEqual(len(rejected), 1)
        self.assertIn("budget", rejected[0]["rejection_reason"].lower())

    def test_error_status_flushes_to_db_even_inside_throttle_window(self):
        from studio import config
        with tempfile.TemporaryDirectory() as tmp:
            orig_db = config.DB_PATH
            config.DB_PATH = os.path.join(tmp, "herr.db")
            try:
                config.db_init()
                engine.init_harness_db()
                r = VulnerabilityHarnessRunner(run_id="t-errsync", project="not_a_slug", use_skills=False)
                with engine._settings_lock:
                    c = engine.sqlite3.connect(config.DB_PATH)
                    c.execute(
                        "INSERT INTO vulnerability_harness_runs (run_id, project, status, stage, created_at) "
                        "VALUES (?, ?, 'running', 'init', ?)",
                        ("t-errsync", "not_a_slug", time.time()),
                    )
                    c.commit()
                    c.close()
                r.run()
                st = engine.get_harness_status("t-errsync")
                self.assertEqual(st["status"], "error")
            finally:
                config.DB_PATH = orig_db

    def test_retry_after_nan_does_not_sleep_15s_and_closes_http_error(self):
        import io
        import urllib.error
        from unittest.mock import MagicMock

        closed = {"n": 0}

        class TrackingHTTPError(urllib.error.HTTPError):
            def close(self):
                closed["n"] += 1
                super().close()

        calls = {"n": 0}

        def fake_urlopen(req, timeout=60):
            calls["n"] += 1
            if calls["n"] == 1:
                raise TrackingHTTPError(req.full_url, 503, "Unavailable", {"Retry-After": "nan"}, io.BytesIO(b"busy"))
            resp = MagicMock()
            resp.__enter__.return_value.read.return_value = json.dumps({
                "choices": [{"message": {"content": "[]"}}], "usage": {"total_tokens": 5},
            }).encode("utf-8")
            return resp

        with patch("studio.omniroute_bridge.omniroute_enabled", return_value=True), \
             patch("studio.omniroute_bridge.api_base", return_value="https://omni.example/v1"), \
             patch("studio.omniroute_bridge._headers", return_value={}), \
             patch("urllib.request.urlopen", side_effect=fake_urlopen), \
             patch("studio.harness.engine.time.sleep") as mock_sleep:
            text, _ = engine._llm_chat("hunt", model="auto/best-coding")
        self.assertEqual(text, "[]")
        self.assertEqual(closed["n"], 1)
        self.assertLess(mock_sleep.call_args[0][0], 2.0)


if __name__ == "__main__":
    unittest.main()
