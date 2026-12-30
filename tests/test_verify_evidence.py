"""CLI and verification tests for ``python -m shipready verify-evidence``."""
from __future__ import annotations

import io
import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from shipready.__main__ import main
from shipready.report_exports import PackageArtifact, write_evidence_package_file

REPO_ROOT = Path(__file__).resolve().parents[1]
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 80


@pytest.fixture()
def valid_zip(tmp_path):
    ev = tmp_path / "ev"
    ev.mkdir()
    (ev / "a.png").write_bytes(PNG)
    (ev / "a.observation.json").write_text('{"status":"PASS"}', encoding="utf-8")
    (ev / "b.png").write_bytes(PNG)
    (ev / "b.observation.json").write_text('{"status":"FAIL"}', encoding="utf-8")
    cases = [
        {"case_id": "a", "title": "A", "status": "PASS", "expected": 1, "actual": 1},
        {"case_id": "b", "title": "B", "status": "FAIL", "expected": 1, "actual": 2},
    ]
    artifacts = [
        PackageArtifact("a", "a.png", ev / "a.png", "screenshot"),
        PackageArtifact("a", "a.observation.json", ev / "a.observation.json", "observation"),
        PackageArtifact("b", "b.png", ev / "b.png", "screenshot"),
        PackageArtifact("b", "b.observation.json", ev / "b.observation.json", "observation"),
    ]
    path, manifest = write_evidence_package_file(
        tmp_path, run_id="run_ok", cases=cases, artifacts=artifacts, status="PARTIAL",
    )
    return path, manifest


def _rewrite(src: Path, dst: Path, *, drop=(), replace=None, add=None, edit_manifest=None) -> Path:
    replace = replace or {}
    add = add or {}
    drop = set(drop)
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            if info.filename in drop:
                continue
            if info.filename == "manifest.json":
                data = json.loads(zin.read(info))
                if edit_manifest:
                    edit_manifest(data)
                zout.writestr(info.filename, json.dumps(data, ensure_ascii=False).encode("utf-8"))
            else:
                body = replace.get(info.filename, zin.read(info))
                zout.writestr(info.filename, body)
        for name, body in add.items():
            if isinstance(body, str):
                body = body.encode("utf-8")
            zout.writestr(name, body)
    return dst


def _run_subprocess(zip_path: Path, *extra: str):
    return subprocess.run(
        [sys.executable, "-m", "shipready", "verify-evidence", str(zip_path), *extra],
        cwd=REPO_ROOT, capture_output=True, text=True, timeout=60,
    )


def test_valid_package_passes_via_cli_and_subprocess(valid_zip, capsys):
    path, manifest = valid_zip
    assert main(["verify-evidence", str(path)]) == 0
    out = capsys.readouterr().out.strip()
    assert "用例数=2" in out and f"核验文件数={len(manifest['files'])}" in out and "strict=False" in out
    assert len(out.splitlines()) == 1

    proc = _run_subprocess(path)
    assert proc.returncode == 0, proc.stderr
    assert "校验通过" in proc.stdout and "strict=False" in proc.stdout

    strict_proc = _run_subprocess(path, "--strict")
    assert strict_proc.returncode == 0, strict_proc.stderr
    assert "strict=True" in strict_proc.stdout


def test_deleted_screenshot_fails_and_names_file(valid_zip, tmp_path):
    path, _ = valid_zip
    missing = "artifacts/a/a.png"
    bad = _rewrite(path, tmp_path / "missing-shot.zip", drop={missing})
    proc = _run_subprocess(bad)
    assert proc.returncode != 0
    assert missing in proc.stderr


def test_tampered_screenshot_and_observation_fail_by_size_or_sha256(valid_zip, tmp_path):
    path, _ = valid_zip
    shot = "artifacts/a/a.png"
    bad_shot = _rewrite(path, tmp_path / "bad-shot.zip", replace={shot: b"changed"})
    proc = _run_subprocess(bad_shot)
    assert proc.returncode != 0 and shot in proc.stderr
    assert "字节数不符" in proc.stderr or "SHA-256 不符" in proc.stderr

    obs = "artifacts/b/b.observation.json"
    # Flip one byte without changing length to isolate the SHA-256 check.
    with zipfile.ZipFile(path) as zf:
        original = zf.read(obs)
    flipped = (b" " if original[-2:-1] != b" " else b"x") .join([original[:-2], original[-1:]])
    bad_obs = _rewrite(path, tmp_path / "bad-obs.zip", replace={obs: flipped})
    proc2 = _run_subprocess(bad_obs)
    assert proc2.returncode != 0 and "SHA-256 不符" in proc2.stderr and obs in proc2.stderr


def test_unregistered_extra_file_warns_by_default_and_fails_in_strict(valid_zip, tmp_path, capsys):
    path, _ = valid_zip
    extra_name = "artifacts/unregistered-note.txt"
    extra = _rewrite(path, tmp_path / "extra.zip", add={extra_name: "extra"})

    assert main(["verify-evidence", str(extra)]) == 0
    normal_out = capsys.readouterr().out
    assert extra_name in normal_out and "警告" in normal_out and "strict=False" in normal_out

    assert main(["verify-evidence", str(extra), "--strict"]) != 0
    strict_err = capsys.readouterr().err
    assert extra_name in strict_err

    strict_proc = _run_subprocess(extra, "--strict")
    assert strict_proc.returncode != 0 and extra_name in strict_proc.stderr


@pytest.mark.parametrize("evil", ["../outside.txt", "/abs-outside.txt", "..\\outside.txt", "C:/outside.txt", "artifacts/../../outside.txt"])
def test_zip_slip_entries_rejected_before_any_extraction(evil, tmp_path, monkeypatch):
    malicious = tmp_path / "evil.zip"
    with zipfile.ZipFile(malicious, "w") as zf:
        zf.writestr("manifest.json", "{}")
        zf.writestr(evil, "owned")

    work = tmp_path / "cwd"
    work.mkdir()
    monkeypatch.chdir(work)
    proc = _run_subprocess(malicious)
    assert proc.returncode != 0
    assert not (tmp_path / "outside.txt").exists()
    assert not (work / "outside.txt").exists()
    assert not (tmp_path / "abs-outside.txt").exists()
    assert list(work.iterdir()) == []


def test_symlink_and_duplicate_entries_rejected(tmp_path):
    zpath = tmp_path / "symlink.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        info = zipfile.ZipInfo("artifacts/link.png")
        info.create_system = 3
        info.external_attr = 0o120777 << 16
        zf.writestr(info, "target")
    assert main(["verify-evidence", str(zpath)]) != 0


def test_simulated_pass_missing_observation_and_empty_observation_fail(valid_zip, tmp_path):
    path, _ = valid_zip
    obs_path = "artifacts/a/a.observation.json"

    # Remove observation from archive AND from manifest files so pure hash check cannot catch it.
    def strip_obs(manifest):
        manifest["files"] = [r for r in manifest["files"] if r["path"] != obs_path]

    no_obs = _rewrite(path, tmp_path / "no-obs.zip", drop={obs_path}, edit_manifest=strip_obs)
    proc = _run_subprocess(no_obs)
    assert proc.returncode != 0 and "a" in proc.stderr and "observation" in proc.stderr.lower()

    # Remove only from case evidence list as well (case still claims PASS with other evidence? give empty list).
    def clear_evidence(manifest):
        for row in manifest["cases"]:
            if row["case_id"] == "a":
                row["evidence"] = []
        manifest["files"] = [r for r in manifest["files"] if r["path"] != obs_path]

    empty_case = _rewrite(path, tmp_path / "empty-ev.zip", drop={obs_path}, edit_manifest=clear_evidence)
    proc2 = _run_subprocess(empty_case)
    assert proc2.returncode != 0 and "observation" in proc2.stderr.lower() and "关联证据" in proc2.stderr

    # Zero-byte observation updated in manifest hashes must still fail the non-empty check.
    import hashlib

    def zero_obs_manifest(manifest):
        for r in manifest["files"]:
            if r["path"] == obs_path:
                r["bytes"] = 0
                r["sha256"] = hashlib.sha256(b"").hexdigest()

    zero_obs = _rewrite(path, tmp_path / "zero-obs.zip", replace={obs_path: b""}, edit_manifest=zero_obs_manifest)
    proc3 = _run_subprocess(zero_obs)
    assert proc3.returncode != 0 and "observation" in proc3.stderr.lower()


def test_missing_manifest_and_bad_zip_fail(tmp_path):
    empty_zip = tmp_path / "empty.zip"
    with zipfile.ZipFile(empty_zip, "w") as zf:
        zf.writestr("artifacts/a/x.png", PNG)
    assert main(["verify-evidence", str(empty_zip)]) != 0
    not_zip = tmp_path / "not.zip"
    not_zip.write_bytes(b"not a zip")
    assert main(["verify-evidence", str(not_zip)]) != 0
