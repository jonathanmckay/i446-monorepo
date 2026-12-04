#!/usr/bin/env python3
"""Regression (bug 2026-11-25): weekly "1 s897" was closed twice 14s apart
(06:57:10, 06:57:24) by a Python-urllib client, so the second close ate the
12/2 occurrence and the card never appeared that week.

close_todoist_task asks Todoist's activity log before POSTing: a 'completed'
event on this recurring task within DUP_CLOSE_WINDOW_S means the close
already happened, so it skips the POST and reports ok. A reschedule (no
completed event), an old completion, a one-off task, or an activity-API
failure must all still close."""
import importlib.util
import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).parent
_SPEC = importlib.util.spec_from_file_location("did_fast_dedup_test", HERE / "did-fast.py")
_df = importlib.util.module_from_spec(_SPEC)
sys.modules["did_fast_dedup_test"] = _df
_SPEC.loader.exec_module(_df)  # type: ignore[union-attr]


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class Fake:
    def __init__(self, events=None, activity_error=False):
        self.events = events or []
        self.activity_error = activity_error
        self.posts = 0

    def __call__(self, url, method="GET", timeout=15.0):
        if "/activities" in url:
            if self.activity_error:
                raise OSError("boom")
            return 200, json.dumps({"results": self.events}).encode()
        if method == "POST":
            self.posts += 1
            return 204, b""
        return 200, json.dumps({"id": "1", "checked": False,
                                "due": {"date": "2026-12-09", "is_recurring": True}}).encode()


def _ev(seconds_ago, recurring=True):
    return {"event_type": "completed",
            "event_date": _iso(datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)),
            "extra_data": {"is_recurring": recurring}}


class DedupTests(unittest.TestCase):
    def _run(self, fake):
        saved = _df._todoist_request
        _df._todoist_request = fake
        self.addCleanup(setattr, _df, "_todoist_request", saved)
        return _df.close_todoist_task("1", expected_due="2026-12-02")

    def test_second_close_14s_later_is_skipped(self):
        fake = Fake([_ev(14)])
        _tid, ok, err = self._run(fake)
        self.assertTrue(ok, err)
        self.assertEqual(fake.posts, 0, "duplicate close advanced the recurrence again")

    def test_completion_outside_window_still_closes(self):
        fake = Fake([_ev(_df.DUP_CLOSE_WINDOW_S + 60)])
        self.assertTrue(self._run(fake)[1])
        self.assertEqual(fake.posts, 1)

    def test_no_prior_completion_closes(self):
        fake = Fake([])
        self.assertTrue(self._run(fake)[1])
        self.assertEqual(fake.posts, 1)

    def test_one_off_task_not_guarded(self):
        fake = Fake([_ev(5, recurring=False)])
        self._run(fake)
        self.assertEqual(fake.posts, 1)

    def test_activity_api_failure_fails_open(self):
        fake = Fake(activity_error=True)
        self.assertTrue(self._run(fake)[1])
        self.assertEqual(fake.posts, 1)


if __name__ == "__main__":
    unittest.main()
