"""Unit tests for flaky window statistics and quarantine sidecar persistence."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from shipready.flaky import FlakyStore, QuarantineError, summarize_runs


def _run(run_id: str, statuses: dict[str, str], run_status: str | None = None) -> dict:
    rows = [{"id": cid, "status": st} for cid, st in statuses.items()]
    overall = run_status or ("FAIL" if "FAIL" in statuses.values() else "PASS")
    return {"id": run_id, "status": overall, "cases": rows}


class SummarizeRunsTests(unittest.TestCase):
    def test_stable_pass_and_stable_fail_are_not_flaky(self):
        result = summarize_runs([
            _run("r1", {"a": "PASS", "b": "FAIL"}),
            _run("r2", {"a": "PASS", "b": "FAIL"}),
            _run("r3", {"a": "PASS", "b": "FAIL"}),
        ])
        cases = {row["case_id"]: row for row in result["cases"]}
        self.assertFalse(cases["a"]["suspected_flaky"])
        self.assertFalse(cases["b"]["suspected_flaky"])
        self.assertEqual(result["suspected_count"], 0)

    def test_flip_requires_both_pass_and_fail(self):
        runs = [_run("r1", {"a": "PASS"}), _run("r2", {"a": "FAIL"}), _run("r3", {"a": "PASS"})]
        row = summarize_runs(runs)["cases"][0]
        self.assertTrue(row["suspected_flaky"])
        self.assertEqual((row["pass"], row["fail"], row["valid_runs"]), (2, 1, 3))

    def test_blocked_and_unverified_runs_do_not_count_as_flips(self):
        runs = [
            _run("r1", {"a": "PASS"}),
            _run("r2", {"a": "PASS"}),
            _run("r3", {"a": "BLOCKED"}, run_status="BLOCKED"),
            _run("r4", {"a": "UNVERIFIED"}, run_status="UNVERIFIED"),
        ]
        row = summarize_runs(runs)["cases"][0]
        self.assertFalse(row["suspected_flaky"])
        self.assertEqual((row["pass"], row["fail"], row["blocked_unverified"]), (2, 0, 2))

    def test_run_level_blocked_without_case_is_counted_separately(self):
        runs = [
            _run("r1", {"a": "PASS"}),
            _run("r2", {}, run_status="BLOCKED"),
            _run("r3", {"a": "FAIL"}),
        ]
        row = summarize_runs(runs, case_ids=["a"])["cases"][0]
        self.assertEqual((row["pass"], row["fail"], row["blocked_unverified"]), (1, 1, 1))
        self.assertTrue(row["suspected_flaky"])

    def test_only_finished_runs_and_requested_cases_are_reported(self):
        runs = [
            _run("r1", {"a": "PASS", "b": "PASS"}),
            _run("r2", {"a": "FAIL", "b": "PASS"}),
            {"id": "r3", "status": "QUEUED", "cases": [{"id": "a", "status": "FAIL"}]},
        ]
        result = summarize_runs(runs, case_ids=["a"], quarantined_ids=["a"])
        self.assertEqual(result["runs_finished"], 2)
        self.assertEqual(len(result["cases"]), 1)
        self.assertEqual(result["cases"][0]["valid_runs"], 2)
        self.assertTrue(result["cases"][0]["quarantined"])


class FlakyStoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "flaky.sqlite3"
        self.store = FlakyStore(self.path)
        self.store.initialize()

    def test_quarantine_lifecycle_is_audited_and_survives_reopen(self):
        row = self.store.quarantine("good", "save", reason="连跑 5 次有翻转", sample_run_ids=["r1", "r2"])
        self.assertTrue(row["active"])
        with self.assertRaises(QuarantineError) as ctx:
            self.store.quarantine("good", "save", reason="重复加入", sample_run_ids=["r1"])
        self.assertEqual(ctx.exception.status_code, 409)

        reopened = FlakyStore(self.path)
        self.assertEqual(len(reopened.list_quarantines("good")), 1)
        qmap = reopened.quarantine_map(["good"])
        self.assertEqual(list(qmap), ["save"])
        self.assertIn("不参与通过或回归判定", qmap["save"])

        released = reopened.release("good", "save", reason="人工复核后恢复")
        self.assertFalse(released["active"])
        self.assertIsNotNone(released["released_at"])
        self.assertEqual(reopened.quarantine_map(["good"]), {})
        with self.assertRaises(QuarantineError) as ctx:
            reopened.release("good", "save")
        self.assertEqual(ctx.exception.status_code, 404)

        reopened.quarantine("good", "save", reason="再次隔离", sample_run_ids=["r3"])
        actions = [event["action"] for event in reopened.events(scope="good", case_id="save")]
        self.assertEqual(actions, ["quarantined", "released", "quarantined"])

    def test_quarantine_is_scoped_and_validates_inputs(self):
        self.store.quarantine("project:" + "a" * 32, "c1", reason="r", sample_run_ids=["x"])
        self.assertEqual(len(self.store.list_quarantines("good")), 0)
        self.assertEqual(len(self.store.quarantine_map(["project:" + "a" * 32, "good"])), 1)
        with self.assertRaises(QuarantineError):
            self.store.quarantine("../bad", "c1", reason="r", sample_run_ids=["x"])
        with self.assertRaises(QuarantineError):
            self.store.quarantine("good", "bad id!", reason="r", sample_run_ids=["x"])
        with self.assertRaises(QuarantineError):
            self.store.quarantine("good", "c2", reason="   ", sample_run_ids=["x"])


if __name__ == "__main__":
    unittest.main()
