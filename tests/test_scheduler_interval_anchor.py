"""Recurring jobs retain their interval after each scheduled run."""
import os
import time
import unittest
from unittest.mock import patch

from studio import scheduler


class ScheduleAnchorTests(unittest.TestCase):
    def test_intervals_remain_constant(self):
        for hours in (5, 36):
            with self.subTest(hours=hours):
                last = 1800000000.0
                for _ in range(6):
                    nxt = scheduler.compute_next_run(hours, "02:00", from_time=last, anchor=last)
                    self.assertEqual(nxt - last, hours * 3600)
                    last = nxt

    def test_late_and_early_runs_preserve_schedule(self):
        self.assertEqual(scheduler.compute_next_run(5, "02:00", from_time=36001, anchor=1), 54001)
        self.assertEqual(scheduler.compute_next_run(5, "02:00", from_time=1, anchor=100), 100)

    def test_job_uses_scheduled_time_on_failure(self):
        job = {"id": "j", "project": "x", "interval_hours": 5,
               "run_time": "02:00", "next_run": 1000.0}
        with patch.object(scheduler, "schedule_get", return_value=job), \
                patch.object(scheduler, "_update_job_status") as update, \
                patch.object(scheduler.config, "effective_project_target", side_effect=RuntimeError("boom")), \
                patch.object(scheduler.time, "time", return_value=1000.0):
            scheduler._execute_job("j")
        self.assertEqual(update.call_args.kwargs["next_run"], 19000.0)

    def test_job_uses_scheduled_time_on_success(self):
        job = {"id": "j", "project": "x", "interval_hours": 36,
               "run_time": "02:00", "next_run": 1000.0}
        with patch.object(scheduler, "schedule_get", return_value=job), \
                patch.object(scheduler, "_update_job_status") as update, \
                patch.object(scheduler.config, "effective_project_target", return_value={}), \
                patch.object(scheduler, "run_headless_audit", return_value=(True, "ok", 0, 0)), \
                patch.object(scheduler.time, "time", return_value=1000.0):
            scheduler._execute_job("j")
        # Issue #241: claimen skriver next_run=130600.0 en gång och slutstatusen skriver inte över den.
        next_runs = [c.kwargs["next_run"] for c in update.call_args_list if "next_run" in c.kwargs]
        self.assertEqual(next_runs, [130600.0])

    def test_next_run_is_always_in_the_future_when_anchor_hour_differs(self):
        """Issue #241 del 1: compute_next_run med ankare får aldrig returnera en tid <= base_ts."""
        import datetime
        # Ankare kl 03:00 dag 1, run_time="02:00", nu kl 02:30 dag 2 -> efter replace(02:00) hamnade cand i det förflutna!
        anchor = datetime.datetime(2026, 11, 10, 3, 0).timestamp()
        now = datetime.datetime(2026, 11, 11, 2, 30).timestamp()
        nxt = scheduler.compute_next_run(24, "02:00", from_time=now, anchor=anchor)
        self.assertGreater(nxt, now, "next_run hamnade i det förflutna!")

    def test_schedule_edit_during_run_is_kept(self):
        """Issue #241 del 2: om användaren ändrar schemat under körning får den nya next_run inte skrivas över."""
        import tempfile
        from studio import config
        with tempfile.TemporaryDirectory() as tmp:
            old_db = config.DB_PATH
            config.DB_PATH = os.path.join(tmp, "sched.db")
            try:
                job = scheduler.schedule_save({"project": "o/r", "provider": "github",
                                               "interval_hours": 24, "run_time": "02:00"})
                edited_next = [None]
                def audit_with_user_edit(**kw):
                    saved = scheduler.schedule_save({"id": job["id"], "project": "o/r",
                                                     "interval_hours": 168, "run_time": "22:00"})
                    edited_next[0] = saved["next_run"]
                    return True, "ok", 0, 0
                with patch.object(scheduler, "run_headless_audit", side_effect=audit_with_user_edit):
                    scheduler._execute_job(job["id"])
                after = scheduler.schedule_get(job["id"])
                self.assertEqual(after["next_run"], edited_next[0],
                                 "Användarens ändrade next_run skrevs över av det avslutade jobbet!")
            finally:
                config.DB_PATH = old_db


@unittest.skipUnless(hasattr(time, "tzset"), "tzset saknas")
class DaylightSavingTests(unittest.TestCase):
    """Ett fast klockslag ska inte driva en timme vid sommar-/vintertid (Issue #204)."""

    def setUp(self):
        old = os.environ.get("TZ")
        os.environ["TZ"] = "Europe/Stockholm"
        time.tzset()

        def restore():
            if old is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old
            time.tzset()
        self.addCleanup(restore)

    def _chain(self, start):
        import datetime
        nr = datetime.datetime(*start, 2, 0).timestamp()
        hours = []
        for _ in range(5):
            nr = scheduler.compute_next_run(24, "02:00", from_time=nr + 5, anchor=nr)
            hours.append(datetime.datetime.fromtimestamp(nr).hour)
        return hours

    def test_daily_two_oclock_survives_autumn_and_spring_changes(self):
        self.assertEqual(self._chain((2026, 10, 23)), [2] * 5)
        # 2026-03-29 finns inget 02:00 (klockan hoppar till 03:00) – dagen efter är det 02:00 igen.
        self.assertEqual(self._chain((2026, 3, 27)), [2, 3, 2, 2, 2])

