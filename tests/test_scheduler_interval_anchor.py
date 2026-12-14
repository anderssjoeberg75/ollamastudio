"""Recurring jobs retain their interval after each scheduled run."""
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
        self.assertEqual(update.call_args.kwargs["next_run"], 130600.0)
