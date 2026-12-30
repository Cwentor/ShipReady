"""Read-only ZIP export endpoints for legacy and v2 runs."""
from __future__ import annotations

import base64
import io
import json
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from shipready import report_exports, v2_reports
from shipready.api import create_app
from shipready.__main__ import main

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aJ1sAAAAASUVORK5CYII="
)


async def rich_stub(fixture, model_mode, evidence_dir, emit):
    (evidence_dir / "case1.png").write_bytes(PNG)
    (evidence_dir / "case1.observation.json").write_text('{"status":"FAIL","note":"x"}', encoding="utf-8")
    (evidence_dir / "actual-export.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    # File present in the evidence dir but never referenced/registered by a case.
    (evidence_dir / "unregistered-local.txt").write_text("secret sidecar", encoding="utf-8")
    return {
        "status": {"good": "PASS", "faulty": "FAIL"}[fixture],
        "model_mode": model_mode,
        "cases": [
            {"id": "case1", "title": "导出 CSV", "status": "PASS" if fixture == "good" else "FAIL",
             "expected": "包含两列", "actual": "ok" if fixture == "good" else "列数不对",
             "evidence": ["case1.png", "case1.observation.json", "actual-export.csv"]},
        ],
    }


def _wait_run(client: TestClient, run_id: str) -> dict:
    for _ in range(100):
        run = client.get(f"/api/runs/{run_id}").json()
        if run["status"] not in {"QUEUED", "RUNNING"}:
            return run
        time.sleep(0.02)
    raise AssertionError("Run did not finish")


def test_legacy_evidence_zip_export_and_cli_verify(tmp_path):
    with TestClient(create_app(data_dir=tmp_path, verifier=rich_stub)) as client:
        bad_id = client.post("/api/runs", json={"fixture": "faulty", "model_mode": "mock"}).json()["id"]
        run = _wait_run(client, bad_id)
        assert run["status"] == "FAIL"

        res = client.get(f"/api/runs/{bad_id}/evidence.zip")
        assert res.status_code == 200, res.text
        assert res.headers["content-type"].startswith("application/zip")
        assert f"{bad_id}-evidence.zip" in res.headers.get("content-disposition", "")

        zip_path = tmp_path / f"{bad_id}-evidence.zip"
        zip_path.write_bytes(res.content)
        with zipfile.ZipFile(zip_path) as zf:
            manifest = json.loads(zf.read("manifest.json"))
            names = set(zf.namelist())
            assert "report.html" in names and "manifest.json" in names
            assert f"artifacts/case1/case1.png" in names
            assert f"artifacts/case1/actual-export.csv" in names
            assert f"artifacts/case1/case1.observation.json" in names
            assert not any("unregistered-local" in n for n in names)
            assert not any(n.startswith("artifacts/") and "/" not in n[len("artifacts/"):] for n in names)
        assert main(["verify-evidence", str(zip_path)]) == 0
        assert main(["verify-evidence", str(zip_path), "--strict"]) == 0

        # Unregistered file alone on disk is never packed even when present next to evidence.
        ev_dir = tmp_path / "evidence" / bad_id / "unregistered-local.txt"
        assert ev_dir.is_file()

        # Legacy HTML online report links to the new endpoint.
        html = client.get(f"/api/runs/{bad_id}/report.html")
        assert "evidence.zip" in html.text

        # Read-only guarantee: run record and evidence bytes unchanged after export.
        after = client.get(f"/api/runs/{bad_id}").json()
        assert after == run
        assert ev_dir.read_text(encoding="utf-8") == "secret sidecar"

        # Optional baseline comparison is embedded when requested and valid.
        good_id = client.post("/api/runs", json={"fixture": "good", "model_mode": "mock"}).json()["id"]
        _wait_run(client, good_id)
        comp_res = client.get(f"/api/runs/{bad_id}/evidence.zip", params={"baseline": good_id})
        assert comp_res.status_code == 200
        with zipfile.ZipFile(io.BytesIO(comp_res.content)) as zf:
            html_text = zf.read("report.html").decode("utf-8")
            assert "版本对比结论" in html_text and good_id in html_text
        assert client.get(f"/api/runs/{bad_id}/evidence.zip", params={"baseline": bad_id}).status_code == 422
        assert client.get("/api/runs/does-not-exist/evidence.zip").status_code == 404


def test_v2_evidence_zip_export_uses_verified_whitelist(tmp_path):
    shot = tmp_path / "ev_shot.png"
    obs = tmp_path / "ev_obs.json"
    csv_like = tmp_path / "ev_other.json"
    shot.write_bytes(PNG)
    obs.write_text(json.dumps({"case_id": "sum", "status": "PASS", "expected": 5, "actual": 5}), encoding="utf-8")
    csv_like.write_text("{}", encoding="utf-8")
    paths = {"ev_shot": shot, "ev_obs": obs, "ev_other": csv_like}

    saved = {
        "run_id": "v2run9", "project_id": "p9", "revision": "d" * 64,
        "functional_status": "PASS", "status": "PASS", "created_at": "2026-12-30T01:00:00Z",
        "cases": [{"case_id": "sum", "title": "金额求和", "status": "PASS", "expected": 5, "actual": 5,
                   "evidence_ids": ["ev_shot", "ev_obs"]}],
        "observations": [], "events": [],
        "evidence": [
            {"evidence_id": "ev_shot", "filename": "ev_shot.png", "kind": "screenshot", "case_id": "sum"},
            {"evidence_id": "ev_obs", "filename": "ev_obs.json", "kind": "observation", "case_id": "sum"},
            {"evidence_id": "ev_other", "filename": "ev_other.json", "kind": "observation", "case_id": "other"},
        ],
    }
    services = SimpleNamespace(
        get_run=lambda _id: saved,
        verified_evidence_path=lambda _rid, eid: paths[eid],
    )
    diagnostics = {"source": None, "impact": None, "analysis": [], "limitations": []}
    with TestClient(create_app(data_dir=tmp_path / "app")) as client, patch.object(
        v2_reports, "_run_services", return_value=services,
    ), patch.object(v2_reports, "_diagnostics", return_value=diagnostics):
        res = client.get("/api/v2/runs/v2run9/evidence.zip")
        assert res.status_code == 200, res.text
        assert "v2run9-evidence.zip" in res.headers.get("content-disposition", "")
        out = tmp_path / "v2.zip"
        out.write_bytes(res.content)
        with zipfile.ZipFile(out) as zf:
            manifest = json.loads(zf.read("manifest.json"))
            names = set(zf.namelist())
            # Only evidence_ids linked to case 'sum' are packed; unlinked ev_other is excluded.
            assert "artifacts/sum/ev_shot.png" in names
            assert "artifacts/sum/ev_obs.json" in names
            assert not any("ev_other" in n for n in names)
            case_entry = manifest["cases"][0]
            assert case_entry["observation_files"] == ["artifacts/sum/ev_obs.json"]
            html_text = zf.read("report.html").decode("utf-8")
            assert "http://" not in html_text and "https://" not in html_text
        assert main(["verify-evidence", str(out), "--strict"]) == 0

        html = client.get("/api/v2/runs/v2run9/report.html")
        assert "evidence.zip" in html.text


def test_legacy_pass_case_with_missing_observation_fails_verification(tmp_path):
    with TestClient(create_app(data_dir=tmp_path, verifier=rich_stub)) as client:
        rid = client.post("/api/runs", json={"fixture": "good"}).json()["id"]
        run = _wait_run(client, rid)
        assert run["status"] == "PASS"
        # Observation disappears from disk after the run; export is read-only and fails closed at verify time.
        obs_file = tmp_path / "evidence" / rid / "case1.observation.json"
        obs_file.unlink()
        res = client.get(f"/api/runs/{rid}/evidence.zip")
        assert res.status_code == 200
        zpath = tmp_path / "missing-obs-evidence.zip"
        zpath.write_bytes(res.content)
        assert main(["verify-evidence", str(zpath)]) != 0
        assert client.get(f"/api/runs/{rid}").json()["status"] == "PASS"


def test_oversize_package_returns_413(tmp_path, monkeypatch):
    monkeypatch.setattr(report_exports, "MAX_PACKAGE_BYTES", 64)
    # write_evidence_package_file takes max_bytes default bound at def time; patch function default too.
    monkeypatch.setitem(report_exports.write_evidence_package_file.__kwdefaults__, "max_bytes", 64)
    with TestClient(create_app(data_dir=tmp_path, verifier=rich_stub)) as client:
        rid = client.post("/api/runs", json={"fixture": "faulty"}).json()["id"]
        _wait_run(client, rid)
        res = client.get(f"/api/runs/{rid}/evidence.zip")
        assert res.status_code == 413
