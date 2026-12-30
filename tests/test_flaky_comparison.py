"""Tests for the QUARANTINED comparison bucket and Markdown rendering."""
from __future__ import annotations

import unittest

from shipready.comparison import CATEGORIES, QUARANTINE_CATEGORY, compare_runs
from shipready.comparison_notes import comparison_markdown


def _run(run_id: str, statuses: dict[str, str], *, criterion: str = "预期一致") -> dict:
    cases, manifest, refs = [], {}, []
    for cid, status in statuses.items():
        proof = f"{cid}.png"
        cases.append({"id": cid, "title": cid, "status": status, "expected": criterion, "evidence": [proof]})
        manifest[proof] = {"filename": proof, "bytes": 100, "sha256": "a" * 64}
        refs.append({"case_id": cid, "requirement_id": f"REQ-{cid}"})
    return {
        "id": run_id, "fixture": "good", "model_mode": "mock",
        "status": "FAIL" if "FAIL" in statuses.values() else "PASS",
        "cases": cases,
        "metadata": {"evidence_manifest": list(manifest.values()), "requirement_refs": refs},
    }


class QuarantineComparisonTests(unittest.TestCase):
    def test_legacy_output_without_quarantine_is_unchanged(self):
        result = compare_runs(_run("b", {"a": "PASS"}), _run("c", {"a": "FAIL"}))
        self.assertEqual(result["counts"], dict(zip(CATEGORIES, [1, 0, 0, 0, 0], strict=True)))
        self.assertNotIn(QUARANTINE_CATEGORY, result["counts"])
        md = comparison_markdown(result)
        self.assertNotIn("QUARANTINED", md)
        self.assertIn("回归 (REGRESSION) | 1", md)

    def test_quarantined_case_never_counts_as_regression(self):
        baseline = _run("b", {"flip": "PASS", "real_bug": "PASS"})
        current = _run("c", {"flip": "FAIL", "real_bug": "FAIL"})
        result = compare_runs(baseline, current, quarantined={"flip": "连跑 5 次有翻转"})
        self.assertEqual(result["counts"]["REGRESSION"], 1)
        self.assertEqual(result["counts"][QUARANTINE_CATEGORY], 1)
        self.assertEqual(result["status"], "COMPARED")
        rows = {row["id"]: row for row in result["cases"]}
        self.assertEqual(rows["flip"]["category"], QUARANTINE_CATEGORY)
        self.assertEqual(rows["flip"]["reason_code"], "CASE_QUARANTINED")
        self.assertEqual(rows["flip"]["baseline_status"], "PASS")
        self.assertEqual(rows["flip"]["current_status"], "FAIL")
        self.assertEqual(rows["real_bug"]["category"], "REGRESSION")

        md = comparison_markdown(result)
        self.assertIn("已隔离 (QUARANTINED) | 1", md)
        self.assertIn("已隔离 1 条（不参与通过/回归判定）", md)
        self.assertIn("回归 (REGRESSION) | 1", md)

    def test_quarantined_case_is_not_rendered_as_incomparable(self):
        result = compare_runs(
            _run("b", {"flip": "FAIL"}), _run("c", {"flip": "FAIL"}),
            quarantined={"flip": "稳定性待查"},
        )
        md = comparison_markdown(result)
        self.assertIn("不可比 / 未判定 (INCOMPARABLE) | 0", md)
        self.assertNotIn("隔离分类缺少明确标记", md)

    def test_markdown_rejects_unconfirmed_quarantine_claim(self):
        forged = compare_runs(_run("b", {"x": "PASS"}), _run("c", {"x": "PASS"}))
        forged["cases"][0] = {
            **forged["cases"][0], "category": QUARANTINE_CATEGORY, "reason_code": "SAME_CRITERION",
        }
        md = comparison_markdown(forged)
        self.assertNotIn("已隔离 (QUARANTINED) | 1", md)
        self.assertIn("隔离分类缺少明确标记", md)


if __name__ == "__main__":
    unittest.main()
