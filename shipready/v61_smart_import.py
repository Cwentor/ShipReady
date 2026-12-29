"""V6.1 bounded binary upload + local immutable revision handoff.

The browser sends bytes as native Blob parts, not base64 JSON. No route accepts
a local path, program, service registration or archive extraction destination.
The transport spool is ephemeral; only the independently filtered snapshot can
be committed. Archive inspection is structural, not a secret-content scanner.
"""
from __future__ import annotations

import asyncio
import threading
import json
import re
import stat
import struct
import tempfile
import zipfile
import zlib
from contextlib import ExitStack, contextmanager
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from . import v2_projects as projects
from . import v6_import_preflight as preflight
from .v2_common import data_dir, error

router = APIRouter()
MIB = 1024 * 1024
ZIP_UPLOAD_LIMIT = 512 * MIB
FOLDER_UPLOAD_LIMIT = 128 * MIB
NESTED_ZIP_LIMIT = 64 * MIB
MAX_SCAN_ENTRIES = 60000
MAX_CENTRAL_DIRECTORY = 32 * MIB
MAX_DECLARED_ZIP_BYTES = 4 * 1024 * MIB
MAX_FRAME_METADATA = 4096
MAX_IGNORE_SAMPLE = 200
UPLOAD_TIMEOUT_SECONDS = 120
_UPLOAD_SLOTS = threading.BoundedSemaphore(2)
_CHUNK = 65536
_ZIP_TYPE = "application/zip"
_FOLDER_TYPE = "application/x-shipready-files"
_SOURCE_ARCHIVE = re.compile(r"(?:^|[-_.])source\.zip$", re.I)
_SOURCE_GENERATED = {"dist", "build", "out", "target", "obj", "bin"}
_EXTRA_CACHE = {
    "pip-cache", "npm-cache", "_cacache", ".npm", ".pnpm-store",
    ".yarn-cache", "bower_components", ".gradle", ".m2", ".cargo-cache",
    "coverage", ".nyc_output", "test-results", "playwright-report",
}
_DATA_SUFFIX = re.compile(r"\.(?:sqlite(?:3)?|db)(?:-(?:wal|shm|journal))?$|\.log(?:\.\d+)?$|\.(?:dump|bak)$", re.I)
_ARCHIVE_SUFFIX = re.compile(r"\.(?:zip|7z|rar|tar|gz|tgz|xz|bz2|whl)$", re.I)


def smart_ignore_reason(path: str, mode: str = "source") -> str | None:
    """Path-only conservative exclusions; cannot discover arbitrary embedded secrets."""
    reason = projects._ignore_reason(path)
    if reason:
        return reason
    parts = path.casefold().split("/")
    leaf = parts[-1]
    # Only directory components are considered generated in this lane.
    directories = parts[:-1]
    if any(p in _EXTRA_CACHE for p in directories):
        return "DEPENDENCY_OR_TOOL_CACHE"
    if mode == "source" and any(p in _SOURCE_GENERATED for p in directories):
        return "GENERATED_BUILD_OUTPUT"
    if _DATA_SUFFIX.search(leaf) or any(p in {"logs", "log"} for p in directories) or leaf == ".coverage":
        return "POTENTIAL_BUSINESS_DATA_OR_LOG"
    if _ARCHIVE_SUFFIX.search(leaf):
        return "ARCHIVE_NOT_SOURCE_FILE"
    if leaf.endswith((".lnk", ".url")):
        return "SHORTCUT_NOT_SOURCE_FILE"
    return None


def _stage_parent() -> Path:
    parent = data_dir() / "v2_projects" / "staging"
    parent.mkdir(parents=True, exist_ok=True)
    if projects._is_link(parent.parent) or projects._is_link(parent):
        error(409, "INVALID_SNAPSHOT", "临时导入位置异常。")
    return parent


def _record_ignored(items: list[dict[str, str]], counts: dict[str, int],
                    path: str, reason: str) -> None:
    counts[reason] = counts.get(reason, 0) + 1
    if len(items) < MAX_IGNORE_SAMPLE:
        items.append({"path": path, "reason": reason})


def _validate_zip_directory(stream: BinaryIO) -> int:
    # Check the small end record before ZipFile allocates a central-directory
    # buffer. Single-disk standard ZIP only; ZIP64/multivolume/SFX rejected.
    stream.seek(0, 2)
    size = stream.tell()
    stream.seek(max(0, size - 65557))
    tail = stream.read(65557)
    position = tail.rfind(b"PK\x05\x06")
    if position < 0 or len(tail) - position < 22:
        error(422, "INVALID_ZIP", "ZIP 末尾目录记录不完整。")
    values = struct.unpack_from("<4s4H2LH", tail, position)
    _, disk, central_disk, disk_entries, entries, central_bytes, central_offset, comment = values
    if position + 22 + comment != len(tail) or disk or central_disk or disk_entries != entries:
        error(422, "INVALID_ZIP", "不支持分卷 ZIP 或有附加数据的 ZIP。")
    # The explicit entry bound also excludes ZIP64's sentinel count.
    if entries > MAX_SCAN_ENTRIES or central_bytes > MAX_CENTRAL_DIRECTORY:
        error(413, "SMART_IMPORT_LIMIT", "ZIP 目录超过 60,000 项或 32 MiB 安全上限。")
    absolute_eocd = size - len(tail) + position
    if central_offset + central_bytes != absolute_eocd:
        error(422, "INVALID_ZIP", "ZIP 目录偏移不一致或使用不支持的 ZIP64/SFX 格式。")
    stream.seek(0)
    return entries


def _read_infos(archive: zipfile.ZipFile, expected_count: int) -> list[tuple[str, zipfile.ZipInfo]]:
    infos = archive.infolist()
    if len(infos) != expected_count:
        error(422, "INVALID_ZIP", "ZIP 目录成员数量不一致。")
    paths = projects._Paths()
    result = []
    declared = 0
    for info in infos:
        raw = info.orig_filename
        if "\x00" in raw:
            error(422, "INVALID_PATH", "ZIP 路径包含空字符。")
        directory = info.is_dir()
        path = paths.add(raw[:-1] if directory else raw, directory)
        kind = stat.S_IFMT(info.external_attr >> 16)
        # Reject links, Windows reparse points, special files even when they
        # would have been filtered. Never extract via ZipFile.extract().
        if (kind not in (0, stat.S_IFREG, stat.S_IFDIR)
                or (kind == stat.S_IFDIR and not directory)
                or (kind == stat.S_IFREG and directory)
                or (info.external_attr & 0x0400)):
            error(422, "UNSAFE_ZIP_MEMBER", "ZIP 含符号链接、重解析点或特殊文件。")
        if info.flag_bits & 1:
            error(422, "ENCRYPTED_ZIP", "不支持加密 ZIP。")
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            error(422, "UNSUPPORTED_ZIP_METHOD", "只支持标准 STORE/DEFLATE ZIP。")
        if info.header_offset < 0 or info.header_offset >= archive.start_dir:
            error(422, "INVALID_ZIP", "ZIP 成员偏移无效。")
        if info.file_size < 0 or info.compress_size < 0 or (directory and info.file_size != 0):
            error(422, "INVALID_ZIP", "ZIP 成员大小无效。")
        declared += info.file_size
        if declared > MAX_DECLARED_ZIP_BYTES:
            error(413, "SMART_IMPORT_LIMIT", "ZIP 声明总展开大小超过 4 GiB（含被排除项）。")
        result.append((path, info))
    return result


def _nested_candidate(rows: list[tuple[str, zipfile.ZipInfo]]) -> tuple[str, zipfile.ZipInfo] | None:
    candidates = []
    for path, info in rows:
        if info.is_dir() or projects._ignore_reason(path) or not _SOURCE_ARCHIVE.search(PurePosixPath(path).name):
            continue
        # Ignore source-named ZIPs inside dependencies, cache and build; not
        # arbitrary nested application archives. Never guess among candidates.
        if smart_ignore_reason(path.rsplit("/", 1)[0] + "/project.txt" if "/" in path else "project.txt", "source"):
            continue
        candidates.append((path, info))
    if len(candidates) > 1:
        error(422, "AMBIGUOUS_SOURCE_ARCHIVE", "发现多个源码 ZIP，请单独选择实际要导入的源码包。")
    return candidates[0] if candidates else None


def _check_member_bound(info: zipfile.ZipInfo, limit: int) -> None:
    if info.file_size > limit:
        error(413, "SMART_IMPORT_LIMIT", "保留文件或内层源码 ZIP 超过安全大小限制。")
    if info.file_size > MIB and info.file_size > max(1, info.compress_size) * 500:
        error(413, "ZIP_EXPANSION_RATIO", "ZIP 保留成员压缩比异常，拒绝展开。")


def _accepted_rows(rows: list[tuple[str, zipfile.ZipInfo]], mode: str) -> tuple[list, list, dict, int]:
    ignored: list[dict[str, str]] = []
    counts: dict[str, int] = {}
    accepted = []
    total = 0
    for path, info in rows:
        if info.is_dir():
            continue
        reason = smart_ignore_reason(path, mode)
        if reason:
            _record_ignored(ignored, counts, path, reason)
            continue
        _check_member_bound(info, projects.MAX_FILE_BYTES)
        total += info.file_size
        if total > projects.MAX_TOTAL_BYTES or len(accepted) >= projects.MAX_FILES:
            error(413, "SMART_IMPORT_LIMIT", "保留源码超过 2,000 文件或 64 MiB；请缩小项目范围。")
        accepted.append((path, info))
    if not accepted:
        error(422, "EMPTY_SNAPSHOT", "过滤后没有可导入文件。")
    return accepted, ignored, counts, total


# A common single top-level directory alone is not sufficient: src/, app/
# and other genuine source subtrees must keep their relative paths. A wrapper
# is normalized only when its immediate contents contain a project marker.
_PROJECT_ROOT_MARKERS = {
    "package.json", "pyproject.toml", "requirements.txt", "setup.py",
    "pom.xml", "build.gradle", "build.gradle.kts", "settings.gradle",
    "cargo.toml", "go.mod", "gemfile", "cmakelists.txt", "composer.json",
    "compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml",
}
_SEMANTIC_ROOTS = {
    "src", "source", "app", "lib", "packages", "frontend", "backend",
    "test", "tests", "docs", "examples", "public", "static", "assets",
    "dist", "build", "out",
}


def _strip_project_wrapper(accepted: list, ignored: list) -> tuple[list, list, str | None]:
    split = [path.split("/") for path, _ in accepted]
    if not split or any(len(parts) < 2 for parts in split):
        return accepted, ignored, None
    prefix = split[0][0]
    if prefix.casefold() in _SEMANTIC_ROOTS or any(parts[0] != prefix for parts in split):
        return accepted, ignored, None
    if not any(len(parts) == 2 and parts[1].casefold() in _PROJECT_ROOT_MARKERS for parts in split):
        return accepted, ignored, None
    # Original canonical paths, duplicates and link attributes were checked
    # before this transformation. Exact common-prefix removal is injective.
    lead = prefix + "/"
    normalized = [(path[len(lead):], info) for path, info in accepted]
    ignored_normalized = [
        {**item, "path": item["path"][len(lead):]} if item["path"].startswith(lead) else item
        for item in ignored
    ]
    return normalized, ignored_normalized, prefix


@contextmanager
def _zip_selection(stream: BinaryIO, mode: str, spool_dir: Path | None = None):
    """Yield selected archive and its plan. Metadata only until caller opens rows."""
    try:
        with ExitStack() as stack:
            outer_count = _validate_zip_directory(stream)
            outer = stack.enter_context(zipfile.ZipFile(stream))
            outer_rows = _read_infos(outer, outer_count)
            candidate = _nested_candidate(outer_rows)
            selection = "archive"
            nested_path = None
            outside_files = 0
            selected = outer
            selected_rows = outer_rows
            if candidate is not None:
                nested_path, member = candidate
                _check_member_bound(member, NESTED_ZIP_LIMIT)
                if member.file_size == 0:
                    error(422, "INVALID_ZIP", "内层源码 ZIP 为空。")
                # Temporary compressed container, not decompressed source
                # entries. No second nested-source stage is permitted.
                inner_stream = stack.enter_context(tempfile.SpooledTemporaryFile(max_size=2 * MIB, mode="w+b", dir=spool_dir))
                actual = 0
                with outer.open(member, "r") as source:
                    while chunk := source.read(_CHUNK):
                        actual += len(chunk)
                        if actual > NESTED_ZIP_LIMIT or actual > member.file_size:
                            error(413, "SMART_IMPORT_LIMIT", "内层 ZIP 实际大小超出安全限制。")
                        inner_stream.write(chunk)
                if actual != member.file_size:
                    error(422, "INVALID_ZIP", "内层 ZIP 长度与目录不符。")
                inner_count = _validate_zip_directory(inner_stream)
                selected = stack.enter_context(zipfile.ZipFile(inner_stream))
                selected_rows = _read_infos(selected, inner_count)
                if _nested_candidate(selected_rows) is not None:
                    error(422, "NESTED_ARCHIVE_LIMIT", "最多支持一层内嵌源码 ZIP。")
                selection = "nested_source_zip"
                outside_files = sum(not item.is_dir() for path, item in outer_rows if path != nested_path)
            accepted, ignored, counts, total = _accepted_rows(selected_rows, mode)
            accepted, ignored, stripped_root = _strip_project_wrapper(accepted, ignored)
            summary = {
                "schema": "shipready.smart-import.v1",
                "selection": selection,
                "nested_archive_path": nested_path,
                "stripped_root_prefix": stripped_root,
                "outer_entries": outer_count,
                "outer_declared_bytes": sum(info.file_size for _, info in outer_rows),
                "outer_files_not_selected": outside_files,
                "selected_entries": len(selected_rows),
                "selected_declared_bytes": sum(info.file_size for _, info in selected_rows),
                "retained_files": len(accepted), "retained_bytes": total,
                "ignored_files": sum(counts.values()),
                "ignored_reasons": counts,
                "ignored_paths_sampled": len(ignored),
                "ignored_paths_truncated": sum(counts.values()) > len(ignored),
                "secret_content_scanned": False,
                "target_commands_executed": False,
            }
            yield selected, accepted, ignored, summary
    except (zipfile.BadZipFile, zipfile.LargeZipFile, RuntimeError, EOFError, NotImplementedError,
            ValueError, struct.error, zlib.error, OverflowError):
        error(422, "INVALID_ZIP", "ZIP 损坏或不能安全读取。")


def inspect_zip_metadata(stream: BinaryIO, mode: str = "source") -> dict[str, Any]:
    """Trusted local diagnostic, never published as a host-path accepting API."""
    stream.seek(0, 2)
    if stream.tell() > ZIP_UPLOAD_LIMIT:
        error(413, "SMART_IMPORT_LIMIT", "ZIP 超过 512 MiB。")
    with _zip_selection(stream, mode) as (_, _, _, summary):
        return dict(summary)


def _load_zip(stream: BinaryIO, stage: projects._Stage, mode: str) -> None:
    with _zip_selection(stream, mode, stage.directory) as (archive, accepted, ignored, summary):
        for path, info in accepted:
            with archive.open(info, "r") as source:
                stage.add(path, source)
            if stage.files[-1]["size"] != info.file_size:
                error(422, "INVALID_ZIP", "实际解压长度与 ZIP 目录不符。")
        stage.ignored.extend(ignored)
        stage.smart_import = summary


class _FrameStream:
    def __init__(self, stream: BinaryIO, length: int):
        self.stream = stream
        self.remaining = length

    def read(self, n: int) -> bytes:
        expected = min(n, self.remaining)
        if not expected:
            return b""
        value = self.stream.read(expected)
        if len(value) != expected:
            error(422, "INVALID_FILE_STREAM", "文件内容帧不完整。")
        self.remaining -= expected
        return value


def _load_files(stream: BinaryIO, stage: projects._Stage, mode: str) -> None:
    stream.seek(0, 2)
    end = stream.tell()
    stream.seek(0)
    counts: dict[str, int] = {}
    ignored: list[dict[str, str]] = []
    entries = 0
    declared_bytes = 0
    while True:
        length = stream.read(4)
        if len(length) != 4:
            error(422, "INVALID_FILE_STREAM", "缺少文件流结束标识。")
        size = struct.unpack(">I", length)[0]
        if size == 0:
            if stream.tell() != end:
                error(422, "INVALID_FILE_STREAM", "文件流结束后存在额外内容。")
            break
        entries += 1
        if entries > MAX_SCAN_ENTRIES or size > MAX_FRAME_METADATA:
            error(413, "SMART_IMPORT_LIMIT", "目录成员数量或单文件路径元数据超限。")
        metadata = stream.read(size)
        if len(metadata) != size:
            error(422, "INVALID_FILE_STREAM", "文件元数据帧不完整。")
        try:
            row = json.loads(metadata.decode("utf-8"), object_pairs_hook=projects._object_pairs)
            if not isinstance(row, dict) or set(row) != {"path", "size"}:
                raise ValueError("fields")
            if not isinstance(row["path"], str) or type(row["size"]) is not int or row["size"] < 0:
                raise ValueError("types")
        except (ValueError, UnicodeError, RecursionError):
            error(422, "INVALID_FILE_STREAM", "文件元数据不合法。")
        path = stage.paths.add(row["path"])
        length = row["size"]
        declared_bytes += length
        if length > end - stream.tell():
            error(422, "INVALID_FILE_STREAM", "声明的文件内容超出上传长度。")
        reason = smart_ignore_reason(path, mode)
        if reason:
            _record_ignored(ignored, counts, path, reason)
            stream.seek(length, 1)
            continue
        if length > projects.MAX_FILE_BYTES or stage.total_bytes + length > projects.MAX_TOTAL_BYTES:
            error(413, "SMART_IMPORT_LIMIT", "保留文件超过单个 8 MiB 或合计 64 MiB。")
        stage.add(path, _FrameStream(stream, length))
    if not stage.files:
        error(422, "EMPTY_SNAPSHOT", "过滤后没有可导入文件。")
    stage.ignored.extend(ignored)
    stage.smart_import = {
        "schema": "shipready.smart-import.v1", "selection": "directory_or_file",
        "nested_archive_path": None, "stripped_root_prefix": None, "outer_entries": entries,
        "outer_declared_bytes": declared_bytes, "outer_files_not_selected": 0,
        "selected_entries": entries, "selected_declared_bytes": declared_bytes,
        "retained_files": len(stage.files), "retained_bytes": stage.total_bytes,
        "ignored_files": sum(counts.values()), "ignored_reasons": counts,
        "ignored_paths_sampled": len(ignored),
        "ignored_paths_truncated": sum(counts.values()) > len(ignored),
        "secret_content_scanned": False, "target_commands_executed": False,
    }


def _loader(stream: BinaryIO, media_type: str, mode: str):
    def load(stage: projects._Stage) -> None:
        stream.seek(0)
        if media_type == _ZIP_TYPE:
            _load_zip(stream, stage, mode)
        elif media_type == _FOLDER_TYPE:
            _load_files(stream, stage, mode)
        else:
            error(415, "UNSUPPORTED_CONTENT_TYPE", "上传类型不受支持。")
    return load


def _inspect(stream: BinaryIO, media_type: str, payload: projects.ImportInput, project_id: str | None):
    preflight._authorize_import_shape(payload, project_id)
    with tempfile.TemporaryDirectory(prefix="smart-inspect-", dir=_stage_parent()) as directory:
        root = Path(directory)
        stage = projects._Stage(root)
        _loader(stream, media_type, payload.mode)(stage)
        files = sorted(stage.files, key=lambda item: item["path"])
        digest = projects._content_digest(files)
        recognized = projects._recognize(root, files, payload)
        matches, invalid, truncated = preflight._history_matches(
            files, digest, mode=payload.mode, entry=recognized["entry"], service=None)
        screening = stage.smart_import
    preflight._authorize_import_shape(payload, project_id)
    return {
        "schema": "shipready.import-preflight.v1",
        "status": "DUPLICATE_SNAPSHOT" if matches else "READY_TO_IMPORT",
        "content_digest": digest, "duplicate_matches": matches,
        "counts": {"retained_files": len(files), "ignored_files": screening["ignored_files"],
                   "total_bytes": screening["retained_bytes"]},
        "screening": screening, "mode": payload.mode,
        "readiness": "STATIC_ENTRY_READY_UNTESTED" if payload.mode == "static" and recognized["static_ready"]
                     else "SOURCE_ONLY_OR_NOT_READY",
        "can_run_hint": bool(recognized["can_run"]), "actual_run": False,
        "requires_explicit_import": True, "target_project_id": project_id,
        "parent_revision": payload.parent_revision,
        "matching_history_limit": 10, "invalid_existing_count": invalid,
        "history_search_truncated": truncated,
        "source_persisted": False, "target_commands_executed": False, "service_probed": False,
    }


def _request_metadata(request: Request, commit: bool):
    allowed = {"name", "mode", "parent_revision"}
    if commit:
        allowed |= {"content_digest", "allow_duplicate"}
    projects._reject_query(request, allowed)
    query = request.query_params
    mode = query.get("mode", "source")
    if mode not in {"source", "static"}:
        error(422, "INVALID_IMPORT", "智能导入仅接受静态或源码快照，不登记运行服务。")
    payload = projects._payload({"name": query.get("name"), "mode": mode,
                                 "parent_revision": query.get("parent_revision"), "files": []})
    digest = query.get("content_digest")
    allow = query.get("allow_duplicate", "false")
    if commit and (not digest or not re.fullmatch(r"[0-9a-f]{64}", digest) or allow not in {"true", "false"}):
        error(422, "INVALID_IMPORT", "提交需要精确预检摘要与有效重复导入选择。")
    return payload, digest, allow == "true"


async def _upload(request: Request, project_id: str | None, commit: bool):
    payload, digest, allow_duplicate = _request_metadata(request, commit)
    await run_in_threadpool(preflight._authorize_import_shape, payload, project_id)
    media = request.headers.get("content-type", "").strip().lower()
    if media not in {_ZIP_TYPE, _FOLDER_TYPE}:
        error(415, "UNSUPPORTED_CONTENT_TYPE", "智能导入需要 ZIP 或二进制目录文件流。")
    if request.headers.get("content-encoding", "identity").lower() != "identity":
        error(415, "UNSUPPORTED_CONTENT_ENCODING", "不支持额外 HTTP 内容压缩。")
    limit = ZIP_UPLOAD_LIMIT if media == _ZIP_TYPE else FOLDER_UPLOAD_LIMIT
    lengths = request.headers.getlist("content-length")
    declared = None
    if lengths:
        if len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,12}", lengths[0]):
            error(400, "INVALID_CONTENT_LENGTH", "上传长度头无效。")
        declared = int(lengths[0])
        if declared > limit:
            error(413, "SMART_IMPORT_LIMIT", "上传体超过所选模式安全上限。")
    if not _UPLOAD_SLOTS.acquire(blocking=False):
        error(429, "SMART_IMPORT_BUSY", "已有两个智能导入正在处理；请完成后再试。")
    try:
        with tempfile.TemporaryDirectory(prefix="smart-transport-", dir=_stage_parent()) as directory:
            # Never persist the incoming complete archive as a project artifact.
            # Content-Length is only a hint; actual received bytes are bounded.
            with (Path(directory) / "upload.bin").open("x+b") as stream:
                total = 0
                try:
                    async with asyncio.timeout(UPLOAD_TIMEOUT_SECONDS):
                        async for chunk in request.stream():
                            total += len(chunk)
                            if total > limit:
                                error(413, "SMART_IMPORT_LIMIT", "实际上传体超过安全上限。")
                            stream.write(chunk)
                except TimeoutError:
                    error(408, "SMART_IMPORT_TIMEOUT", "上传超时，临时文件已清理；请重新选择。")
                except ClientDisconnect:
                    error(400, "SMART_IMPORT_DISCONNECTED", "上传已中断，未保存快照。")
                if total == 0 or declared is not None and declared != total:
                    error(422, "INVALID_UPLOAD_LENGTH", "上传为空或与声明长度不符。")
                stream.flush()
                if commit:
                    return await run_in_threadpool(
                        projects.create_revision, payload, project_id,
                        stage_loader=_loader(stream, media, payload.mode),
                        expected_digest=digest, reject_duplicates=not allow_duplicate)
                return await run_in_threadpool(_inspect, stream, media, payload, project_id)
    except OSError:
        error(503, "SMART_IMPORT_UNAVAILABLE", "临时磁盘不足或无法完成安全导入，请重试。")
    finally:
        _UPLOAD_SLOTS.release()


@router.post("/projects/smart-import-preflight")
async def initial_preflight(request: Request):
    return await _upload(request, None, False)


@router.post("/projects/smart-import", status_code=201)
async def initial_import(request: Request):
    return await _upload(request, None, True)


@router.post("/projects/{project_id}/revisions/smart-import-preflight")
async def append_preflight(project_id: str, request: Request):
    return await _upload(request, project_id, False)


@router.post("/projects/{project_id}/revisions/smart-import", status_code=201)
async def append_import(project_id: str, request: Request):
    return await _upload(request, project_id, True)
