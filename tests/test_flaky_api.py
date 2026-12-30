"""Integration tests for flaky batch reruns, quarantine lifecycle, and comparison."""
from __future__ import annotations

import base64
import tempfile
import time
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from shipready.api import create_app

_PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aJ1sAAAAASUVORK5CYII=")


class ScriptedVerifier:
    """Returns verdicts from a fixed sequence (repeating last); never random."""

    def __init__(self, sequence: list[str], cases: tuple[str, ...] = ("flip",)):
        self.sequence = sequence
        self.cases = cases
        self.calls = 0

    async def __call__(self, fixture, mode, directory, emit):
        self.calls += 1
        verdict = self.sequence[min(self.calls - 1, len(self.sequence) - 1)]
        rows = []
        for cid in self.cases:
            proof = f"{cid}.png"
            (directory / proof).write_bytes(_PNG)
            st = verdict if cid == "flip" else "PASS"
            rows.append({
                "id": cid, "title": cid, "expected": "一致预期", "actual": f"模拟第 {self.calls} 次",
                "status": st, "evidence": [proof],
            })
        return {
            "status": "FAIL" if any(r["status"] == "FAIL" for r in rows) else "PASS",
            "model_mode": mode, "cases": rows,
            "requirement_refs": [
                {"case_id": cid, "requirement_id": f"REQ-{cid}", "source": "fixture.md", "start_line": 1, "end_line": 2}
                for cid in self.cases
            ],
        }


def wait_run(client: TestClient, run_id: str) -> dict:
    for _ in range(200):
        run = client.get(f"/api/runs/{run_id}").json()
        if run["status"] not in {"QUEUED", "RUNNING"}:
            return run
        time.sleep(0.02)
    raise AssertionError("run did not finish")


def wait_batch(client: TestClient, batch_id: str) -> dict:
    for _ in range(200):
        batch = client.get(f"/api/flaky/batches/{batch_id}").json()
        if batch["status"] != "running":
            return batch
        time.sleep(0.02)
    raise AssertionError("batch did not finish")


class FlakyApiTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)

    def test_batch_rerun_is_sequential_independent_and_flags_flaky(self):
        # 1 source run (PASS), then 5 batch runs: FAIL, PASS, FAIL, PASS, PASS.
        verifier = ScriptedVerifier(["PASS", "FAIL", "PASS", "FAIL", "PASS", "PASS"])
        with TestClient(create_app(data_dir=self.data, verifier=verifier)) as client:
            source_id = client.post("/api/runs", json={"fixture": "good"}).json()["id"]
            wait_run(client, source_id)
            res = client.post("/api/flaky/rerun", json={"run_id": source_id, "times": 5, "case_ids": ["flip"]})
            self.assertEqual(res.status_code, 202, res.text)
            batch = wait_batch(client, res.json()["batch_id"])
            self.assertEqual(batch["status"], "completed")
            self.assertTrue(all(r["status"] not in {"QUEUED", "RUNNING"} for r in batch["runs"]))
            self.assertEqual(len(batch["run_ids"]), 5)
            self.assertEqual(len(set(batch["run_ids"])), 5)
            self.assertNotIn(source_id, batch["run_ids"])
            row = batch["summary"]["cases"][0]
            self.assertEqual((row["pass"], row["fail"], row["valid_runs"]), (3, 2, 5))
            self.assertTrue(row["suspected_flaky"])

            # Batch runs are real persisted runs with their own evidence dirs, source run untouched.
            runs = client.get("/api/runs").json()
            self.assertEqual(len(runs), 6)
            source_after = client.get(f"/api/runs/{source_id}").json()
            self.assertEqual(source_after["status"], "PASS")

        # Batch and quarantine state survive a service restart.
        verifier2 = ScriptedVerifier(["PASS"])
        with TestClient(create_app(data_dir=self.data, verifier=verifier2)) as client:
            reopened = client.get(f"/api/flaky/batches/{batch['batch_id']}").json()
            self.assertEqual(reopened["status"], "completed")
            self.assertEqual(len(reopened["run_ids"]), 5)

    def test_blocked_environment_is_not_counted_as_flip(self):
        async def failing_env(fixture, mode, directory, emit):
            failing_env.calls += 1
            if failing_env.calls in {2}:
                raise RuntimeError("simulated browser crash")
            (directory / "flip.png").write_bytes(_PNG)
            return {
                "status": "PASS", "model_mode": mode,
                "cases": [{"id": "flip", "title": "flip", "expected": "x", "actual": "ok", "status": "PASS", "evidence": ["flip.png"]}],
                "requirement_refs": [{"case_id": "flip", "requirement_id": "REQ-flip", "source": "f", "start_line": 1, "end_line": 2}],
            }
        failing_env.calls = 0

        with TestClient(create_app(data_dir=self.data, verifier=failing_env)) as client:
            source_id = client.post("/api/runs", json={"fixture": "good"}).json()["id"]
            wait_run(client, source_id)
            batch_id = client.post("/api/flaky/rerun", json={"run_id": source_id, "times": 5}).json()["batch_id"]
            batch = wait_batch(client, batch_id)
            row = batch["summary"]["cases"][0]
            # source isn't in batch; calls 2..6 = batch runs: call 2 raised (BLOCKED), calls 3..6 PASS (4 runs).
            self.assertEqual((row["pass"], row["fail"], row["blocked_unverified"]), (4, 0, 1))
            self.assertFalse(row["suspected_flaky"])

    def test_manual_quarantine_excludes_regression_and_release_restores_it(self):
        verifier = ScriptedVerifier(["PASS", "FAIL"], cases=("flip", "real"))
        with TestClient(create_app(data_dir=self.data, verifier=verifier)) as client:
            base_id = client.post("/api/runs", json={"fixture": "good"}).json()["id"]
            wait_run(client, base_id)
            curr_id = client.post("/api/runs", json={"fixture": "good"}).json()["id"]
            wait_run(client, curr_id)

            before = client.get(f"/api/runs/{curr_id}/compare", params={"baseline": base_id}).json()
            self.assertEqual(before["counts"]["REGRESSION"], 1)
            self.assertNotIn("QUARANTINED", before["counts"])

            res = client.post("/api/flaky/quarantines", json={
                "run_id": curr_id, "case_id": "flip", "reason": "连跑有翻转",
                "sample_run_ids": [base_id, curr_id],
            })
            self.assertEqual(res.status_code, 201, res.text)
            self.assertTrue(res.json()["active"])

            dup = client.post("/api/flaky/quarantines", json={
                "run_id": curr_id, "case_id": "flip", "reason": "再次",
            })
            self.assertEqual(dup.status_code, 409)

            after = client.get(f"/api/runs/{curr_id}/compare", params={"baseline": base_id}).json()
            self.assertEqual(after["counts"]["REGRESSION"], 0)
            self.assertEqual(after["counts"]["QUARANTINED"], 1)
            self.assertEqual(after["status"], "COMPARED")
            categories = {row["id"]: row["category"] for row in after["cases"]}
            self.assertEqual(categories, {"flip": "QUARANTINED", "real": "UNCHANGED_PASS"})

            md = client.get(f"/api/runs/{curr_id}/compare.md", params={"baseline": base_id}).text
            self.assertIn("已隔离 1 条（不参与通过/回归判定）", md)
            self.assertIn("已隔离 (QUARANTINED) | 1", md)

        # Restart: quarantine remains active and comparison still honors it.
        with TestClient(create_app(data_dir=self.data, verifier=ScriptedVerifier(["PASS"]))) as client:
            listed = client.get("/api/flaky/quarantines", params={"scope": "good"}).json()["quarantines"]
            self.assertEqual([row["case_id"] for row in listed], ["flip"])
            kept = client.get(f"/api/runs/{curr_id}/compare", params={"baseline": base_id}).json()
            self.assertEqual(kept["counts"]["REGRESSION"], 0)

            rel = client.post("/api/flaky/quarantines/release", json={"scope": "good", "case_id": "flip"})
            self.assertEqual(rel.status_code, 200)
            self.assertFalse(rel.json()["active"])
            self.assertEqual(client.post(
                "/api/flaky/quarantines/release", json={"scope": "good", "case_id": "flip"},
            ).status_code, 404)

            restored = client.get(f"/api/runs/{curr_id}/compare", params={"baseline": base_id}).json()
            self.assertEqual(restored["counts"]["REGRESSION"], 1)
            self.assertNotIn("QUARANTINED", restored["counts"])

            actions = [e["action"] for e in client.get(
                "/api/flaky/quarantine-events", params={"scope": "good", "case_id": "flip"},
            ).json()["events"]]
            self.assertEqual(actions, ["released", "quarantined"])

    def test_request_validation_and_origin_guard(self):
        verifier = ScriptedVerifier(["PASS"])
        with TestClient(create_app(data_dir=self.data, verifier=verifier)) as client:
            run_id = client.post("/api/runs", json={"fixture": "good"}).json()["id"]
            done = wait_run(client, run_id)
            self.assertEqual(client.post("/api/flaky/rerun", json={"run_id": run_id, "times": 1}).status_code, 422)
            self.assertEqual(client.post("/api/flaky/rerun", json={"run_id": run_id, "times": 21}).status_code, 422)
            self.assertEqual(client.post("/api/flaky/rerun", json={"run_id": run_id, "times": 5, "bogus": 1}).status_code, 422)
            self.assertEqual(client.post("/api/flaky/quarantines", json={
                "run_id": done["id"], "case_id": "flip", "reason": "   ",
            }).status_code, 422)
            self.assertEqual(client.post("/api/flaky/quarantines", json={
                "run_id": done["id"], "case_id": "flip", "reason": "正常原因", "sample_run_ids": ["nonexistent"],
            }).status_code, 422)
            self.assertEqual(client.post("/api/flaky/quarantines/release", json={
                "scope": "invalid-scope", "case_id": "flip",
            }).status_code, 422)
            bad_origin = client.post("/api/flaky/rerun", json={"run_id": run_id}, headers={"Origin": "https://evil.invalid"})
            self.assertEqual(bad_origin.status_code, 403)


if __name__ == "__main__":
    unittest.main()
