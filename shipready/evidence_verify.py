"""Read-only integrity and verdict-consistency checks for offline evidence ZIPs."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Mapping

from .report_exports import artifact_archive_path

_SHA256_RE = re.compile(r"[0-9a-fA-F]{64}\Z")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_MAX_TOTAL_UNCOMPRESSED = 1024 * 1024 * 1024  # 1 GiB zip-bomb guard
_OBSERVATION_KINDS = {"observation", "api_observation"}


@dataclass
class VerifyResult:
    ok: bool = True
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    case_count: int = 0
    verified_files: int = 0
    strict: bool = False

    def add_error(self, message: str) -> None:
        self.ok = False
        self.errors.append(message)

    @property
    def summary_line(self) -> str:
        return (
            f"校验通过：用例数={self.case_count} "
            f"核验文件数={self.verified_files} strict={self.strict}"
        )


def _unsafe_name_reason(name: Any) -> str | None:
    if not isinstance(name, str) or not name or "\x00" in name:
        return "条目名为空或包含 NUL 字符"
    if "\\" in name:
        return "包含反斜杠路径分隔符"
    if name.startswith("/") or _DRIVE_RE.match(name) or PurePosixPath(name).is_absolute():
        return "绝对路径"
    trimmed = name[:-1] if name.endswith("/") else name
    parts = trimmed.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        return "包含 .. 路径穿越或非法相对路径段"
    return None


def _normalize_case_path(case_id: str, value: Any) -> str | None:
    if isinstance(value, dict):
        value = value.get("path")
    if not isinstance(value, str) or not value:
        return None
    if "/" not in value and "\\" not in value:
        return artifact_archive_path(case_id, value)
    return value


def _manifest_file_rows(manifest: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    raw = manifest.get("files")
    rows: list[Mapping[str, Any]] = []
    if isinstance(raw, list):
        rows = [row for row in raw if isinstance(row, Mapping)]
    elif isinstance(raw, Mapping):
        for path, value in raw.items():
            if isinstance(value, Mapping):
                rows.append({"path": path, **value})
    return rows


def _is_observation_path(rel: str, row: Mapping[str, Any] | None, explicit_obs: set[str]) -> bool:
    base = rel.rsplit("/", 1)[-1]
    if rel in explicit_obs or base == "observation.json" or base.endswith(".observation.json"):
        return True
    return bool(row and row.get("kind") in _OBSERVATION_KINDS)


def verify_evidence_package(zip_path: str | os.PathLike[str], *, strict: bool = False) -> VerifyResult:
    result = VerifyResult(strict=bool(strict))
    archive = Path(zip_path)
    if not archive.is_file():
        result.add_error(f"证据包文件不存在：{archive}")
        return result

    try:
        zf = zipfile.ZipFile(archive, "r")
    except (OSError, zipfile.BadZipFile) as exc:
        result.add_error(f"无法读取 ZIP 文件：{exc}")
        return result

    with zf:
        infos = zf.infolist()
        total_uncompressed = 0
        seen_names: set[str] = set()
        seen_folded: set[str] = set()
        file_members: dict[str, zipfile.ZipInfo] = {}

        # 1. Path-safety check on EVERY member before extracting a single byte.
        for info in infos:
            reason = _unsafe_name_reason(info.filename)
            if reason is not None:
                result.add_error(f"ZIP 条目路径不安全（{reason}）：{info.filename!r}")
                continue
            mode = info.external_attr >> 16
            if stat.S_ISLNK(mode):
                result.add_error(f"ZIP 包含符号链接条目，拒绝解压：{info.filename}")
                continue
            key = info.filename.rstrip("/")
            if info.is_dir():
                continue
            folded = key.casefold()
            if key in seen_names or folded in seen_folded:
                result.add_error(f"ZIP 存在重复或大小写冲突的条目：{info.filename}")
                continue
            seen_names.add(key)
            seen_folded.add(folded)
            file_members[key] = info
            total_uncompressed += max(0, info.file_size)
            if total_uncompressed > _MAX_TOTAL_UNCOMPRESSED:
                result.add_error("ZIP 解压后总大小超过安全上限，疑似压缩炸弹，已拒绝处理")
                return result

        if result.errors:
            # Nothing was extracted; target directory stays untouched.
            return result

        with tempfile.TemporaryDirectory(prefix="shipready-evidence-verify-") as tmp:
            root = Path(tmp)
            root_resolved = root.resolve()
            for rel, info in file_members.items():
                target = root.joinpath(*PurePosixPath(rel).parts)
                if not target.resolve().is_relative_to(root_resolved):
                    result.add_error(f"解压目标越界，已拒绝：{rel}")
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src, target.open("wb") as dst:
                    shutil.copyfileobj(src, dst, length=64 * 1024)

            manifest_path = root / "manifest.json"
            if not manifest_path.is_file():
                result.add_error("压缩包内缺少 manifest.json")
                return result
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, ValueError) as exc:
                result.add_error(f"manifest.json 解析失败：{exc}")
                return result
            if not isinstance(manifest, dict):
                result.add_error("manifest.json 顶层必须是 JSON 对象")
                return result

            manifest_cases = manifest.get("cases")
            if not isinstance(manifest_cases, list) or not isinstance(manifest.get("files"), (list, dict)):
                result.add_error("manifest.json 缺少有效的 files 或 cases 字段")
                return result
            if not isinstance(manifest.get("run_id"), str) or not manifest.get("run_id"):
                result.add_error("manifest.json 缺少有效的 run_id")
            result.case_count = len(manifest_cases)

            expected: dict[str, Mapping[str, Any]] = {}
            for row in _manifest_file_rows(manifest):
                rel = row.get("path")
                reason = _unsafe_name_reason(rel)
                if reason is not None or rel == "manifest.json":
                    result.add_error(f"manifest.json 中存在非法登记路径 {rel!r}（{reason or '不可登记 manifest.json 自身'}）")
                    continue
                size = row.get("bytes")
                digest = row.get("sha256")
                if type(size) is not int or size < 0 or not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
                    result.add_error(f"manifest.json 中 {rel} 的 bytes 或 sha256 格式无效")
                    continue
                if rel in expected:
                    result.add_error(f"manifest.json 重复登记文件：{rel}")
                    continue
                expected[rel] = row

            verified_paths: set[str] = set()
            for rel, row in expected.items():
                target = root.joinpath(*PurePosixPath(rel).parts)
                if not target.is_file() or target.is_symlink():
                    result.add_error(f"文件缺失：{rel}")
                    continue
                actual_size = target.stat().st_size
                size_ok = actual_size == row["bytes"]
                digest = hashlib.sha256()
                with target.open("rb") as stream:
                    for chunk in iter(lambda: stream.read(64 * 1024), b""):
                        digest.update(chunk)
                hash_ok = digest.hexdigest() == str(row["sha256"]).lower()
                if not size_ok:
                    result.add_error(f"字节数不符：{rel}（期望 {row['bytes']}，实际 {actual_size}）")
                if not hash_ok:
                    result.add_error(f"SHA-256 不符：{rel}")
                if size_ok and hash_ok:
                    verified_paths.add(rel)

            result.verified_files = len(verified_paths)

            # 4. Files inside the ZIP that manifest.json did not register.
            extra_files = sorted(set(file_members) - set(expected) - {"manifest.json"})
            for rel in extra_files:
                message = f"包内存在 manifest.json 未登记的文件：{rel}"
                if strict:
                    result.add_error(message + "（--strict 模式按失败处理）")
                else:
                    result.warnings.append(message)

            # 3. Hard consistency between recorded case status and observation evidence.
            for case in manifest_cases:
                if not isinstance(case, dict):
                    result.add_error("manifest.json cases 中存在非对象条目")
                    continue
                cid = str(case.get("case_id") or case.get("id") or "")
                if not cid:
                    result.add_error("manifest.json 中存在缺少 case_id 的用例记录")
                    continue
                status = str(case.get("status") or "").upper()
                raw_ev = case.get("evidence")
                if not isinstance(raw_ev, list):
                    raw_ev = case.get("evidence_files") if isinstance(case.get("evidence_files"), list) else []
                evidence_paths = []
                for value in raw_ev:
                    norm = _normalize_case_path(cid, value)
                    if norm and norm not in evidence_paths:
                        evidence_paths.append(norm)

                explicit_obs_raw = case.get("observation_files")
                explicit_obs = {
                    norm for item in (explicit_obs_raw if isinstance(explicit_obs_raw, list) else [])
                    if (norm := _normalize_case_path(cid, item))
                }
                obs_candidates = [
                    rel for rel in evidence_paths
                    if _is_observation_path(rel, expected.get(rel), explicit_obs)
                ]
                valid_obs = []
                for rel in obs_candidates:
                    if rel in verified_paths:
                        target = root.joinpath(*PurePosixPath(rel).parts)
                        if target.is_file() and target.stat().st_size > 0:
                            valid_obs.append(rel)

                if status in {"PASS", "FAIL"} and not valid_obs:
                    detail = f"，候选 observation 文件缺失或校验失败：{', '.join(obs_candidates)}" if obs_candidates else "，未找到关联的 observation.json"
                    result.add_error(f"用例 {cid} 状态为 {status}，但缺少对应非空的 observation.json{detail}")

                if status == "PASS":
                    if not evidence_paths:
                        result.add_error(f"用例 {cid} 标记为 PASS 但关联证据清单为空（关联证据缺失）")
                    for rel in evidence_paths:
                        if rel not in verified_paths:
                            result.add_error(f"用例 {cid} 标记为 PASS 但关联证据缺失或未通过校验：{rel}")

    return result
