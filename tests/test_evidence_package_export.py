"""Unit tests for offline evidence ZIP packaging and self-contained HTML."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import zipfile
from pathlib import Path

import pytest

from shipready.report_exports import (
    EvidencePackageError,
    EvidencePackageTooLarge,
    PackageArtifact,
    artifact_archive_path,
    build_evidence_zip,
    write_evidence_package_file,
)

PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aJ1sAAAAASUVORK5CYII="
)


def _sample_inputs(tmp_path: Path):
    ev_dir = tmp_path / "source-evidence"
    ev_dir.mkdir(parents=True, exist_ok=True)
    (ev_dir / "c_pass.observation.json").write_text('{"status":"PASS","actual":"ok"}', encoding="utf-8")
    (ev_dir / "c_pass.png").write_bytes(PNG_BYTES)
    (ev_dir / "c_fail.observation.json").write_text('{"status":"FAIL","actual":"wrong"}', encoding="utf-8")
    (ev_dir / "c_fail.png").write_bytes(PNG_BYTES)
    (ev_dir / "actual-export.csv").write_text("Reference,Units\nA,2\n", encoding="utf-8")
    # Unregistered file sitting next to registered ones must not be referenced by callers.
    (ev_dir / "unregistered.txt").write_text("do not pack", encoding="utf-8")

    artifacts = [
        PackageArtifact("c_pass", "c_pass.observation.json", ev_dir / "c_pass.observation.json", "observation"),
        PackageArtifact("c_pass", "c_pass.png", ev_dir / "c_pass.png", "screenshot"),
        PackageArtifact("c_fail", "c_fail.observation.json", ev_dir / "c_fail.observation.json", "observation"),
        PackageArtifact("c_fail", "c_fail.png", ev_dir / "c_fail.png", "screenshot"),
        PackageArtifact("c_fail", "actual-export.csv", ev_dir / "actual-export.csv", "download"),
    ]
    cases = [
        {"case_id": "c_pass", "title": "通过项", "status": "PASS", "expected": "ok", "actual": "ok"},
        {"case_id": "c_fail", "title": "失败项<script>", "status": "FAIL", "expected": "1", "actual": "2"},
    ]
    return cases, artifacts


def _build(tmp_path: Path, **kwargs):
    cases, artifacts = _sample_inputs(tmp_path)
    out = tmp_path / "pkg" / "run1-evidence.zip"
    path, manifest = write_evidence_package_file(
        out.parent, run_id="run1", cases=cases, artifacts=artifacts,
        fixture="faulty", status="FAIL", model_mode="mock",
        created_at="2026-12-30T00:00:00Z",
        revision="b" * 64,
        **kwargs,
    )
    assert path.name.startswith(".evidence-") or path.name.endswith(".zip")
    return path, manifest


def test_zip_layout_manifest_hashes_and_html_summary(tmp_path):
    comparison = {
        "baseline_run_id": "base1", "current_run_id": "run1", "status": "PASS",
        "cases": [{"case_id": "c_fail", "classification": "REGRESSION", "reason": "SAME_RULE",
                   "baseline_status": "PASS", "current_status": "FAIL"}],
    }
    cases, artifacts = _sample_inputs(tmp_path)
    path, manifest = write_evidence_package_file(
        None, run_id="run1", cases=cases, artifacts=artifacts,
        project_id="proj1", revision="a" * 64, status="FAIL", comparison=comparison,
    )
    try:
        assert path.stat().st_size < 1024 * 1024
        with zipfile.ZipFile(path) as zf:
            names = set(zf.namelist())
            assert names == {"report.html", "manifest.json"} | {row["path"] for row in manifest["files"]}
            assert "artifacts/c_pass/c_pass.observation.json" in names
            assert "artifacts/c_fail/actual-export.csv" in names
            assert not any("unregistered" in name for name in names)

            disk_manifest = json.loads(zf.read("manifest.json"))
            assert disk_manifest["run_id"] == "run1"
            assert disk_manifest["project_id"] == "proj1"
            assert disk_manifest["revision"] == "a" * 64
            assert disk_manifest["exported_at"]
            for row in disk_manifest["files"]:
                body = zf.read(row["path"])
                assert len(body) == row["bytes"]
                assert hashlib.sha256(body).hexdigest() == row["sha256"]

            fail_case = next(c for c in disk_manifest["cases"] if c["case_id"] == "c_fail")
            assert fail_case["status"] == "FAIL"
            assert len(fail_case["evidence"]) == 3
            assert fail_case["observation_files"] == ["artifacts/c_fail/c_fail.observation.json"]

            html_text = zf.read("report.html").decode("utf-8")
            assert 'src="artifacts/c_pass/c_pass.png"' in html_text
            assert 'href="artifacts/c_fail/c_fail.png"' in html_text
            assert "版本对比结论" in html_text and "REGRESSION" in html_text
            assert "Manifest 摘要" in html_text and "用例条目" in html_text
            assert "&lt;script&gt;" in html_text and "<script>" not in html_text
            # Self-contained: no remote URLs, external stylesheets, scripts or data-URI base64 images.
            for forbidden in ("http://", "https://", "<link", "<script", "base64,"):
                assert forbidden not in html_text
    finally:
        path.unlink(missing_ok=True)


def test_v2_observation_kind_recorded(tmp_path):
    note = tmp_path / "ev123.json"
    note.write_text('{"case_id":"sum","status":"PASS"}', encoding="utf-8")
    cases = [{"case_id": "sum", "title": "sum", "status": "PASS", "expected": 1, "actual": 1}]
    manifest = build_evidence_zip(
        io.BytesIO(), run_id="v2run", cases=cases,
        artifacts=[PackageArtifact("sum", "ev123.json", note, "observation")],
        project_id="p1", revision="c" * 64, status="PASS",
    )
    entry = manifest["cases"][0]
    assert entry["observation_files"] == ["artifacts/sum/ev123.json"]
    assert manifest["files"][0]["kind"] == "observation"


def test_untrusted_filename_and_size_limit_rejected_and_cleaned(tmp_path):
    cases, artifacts = _sample_inputs(tmp_path)
    bad = artifacts + [PackageArtifact("c_pass", "../escape.png", artifacts[0].path)]
    with pytest.raises(EvidencePackageError):
        build_evidence_zip(io.BytesIO(), run_id="r", cases=cases, artifacts=bad)

    out_dir = tmp_path / "out"
    with pytest.raises(EvidencePackageTooLarge):
        write_evidence_package_file(
            out_dir, run_id="r", cases=cases, artifacts=artifacts, max_bytes=512,
        )
    # A single small file still exceeds a tiny byte budget once manifest/HTML are included.
    tiny_case = [{"case_id": "x", "title": "x", "status": "PASS", "expected": "a" * 50000, "actual": "b"}]
    with pytest.raises(EvidencePackageTooLarge):
        write_evidence_package_file(out_dir, run_id="r", cases=tiny_case, artifacts=[], max_bytes=4096)
    assert list(out_dir.iterdir()) == []


def test_report_html_opens_offline_in_browser_without_external_requests(tmp_path):
    playwright_sync = pytest.importorskip("playwright.sync_api")
    path, _ = _build(tmp_path)
    extract_root = tmp_path / "unpacked"
    with zipfile.ZipFile(path) as zf:
        zf.extractall(extract_root)
    external_requests = []
    failed_requests = []
    try:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch()
            context = browser.new_context(offline=True)
            page = context.new_page()
            page.on("request", lambda req: external_requests.append(req.url) if req.url.startswith(("http://", "https://")) else None)
            page.on("requestfailed", lambda req: failed_requests.append(req.url))
            page.goto((extract_root / "report.html").as_uri())
            assert "离线功能验收证据包" in page.inner_text("body")
            assert "通过项" in page.inner_text("body")
            assert "失败项<script>" in page.inner_text("body")
            imgs = page.locator("figure img")
            assert imgs.count() == 2
            page.wait_for_function(
                "() => Array.from(document.querySelectorAll('figure img'))"
                ".every(img => img.complete && img.naturalWidth > 0)"
            )
            for i in range(imgs.count()):
                assert imgs.nth(i).evaluate("img => img.complete && img.naturalWidth > 0")
            browser.close()
    except playwright_sync.Error as exc:
        pytest.fail(f"Chromium unavailable for offline report check: {exc}")
    assert external_requests == []
    assert failed_requests == []
