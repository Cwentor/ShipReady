"""Ephemeral duplicate import inspection using only the existing bounded importer.

The preflight is not an import, merge, run trigger or authorization token. It
uses the same strict JSON reader, canonical path/ZIP validation, file and byte
budgets, filtering and exact digest algorithm as v2. Staged input is deleted
before returning; historical snapshots are never changed or auto-selected.
"""
from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
from typing import Any
import unicodedata

from fastapi import APIRouter, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from . import v2_projects as projects
from .v2_common import connect, data_dir, error

router = APIRouter()
_SCHEMA = "shipready.import-preflight.v1"
_HISTORY_LIMIT = 10
_SCAN_MATCH_LIMIT = 20


def _authorize_import_shape(req: projects.ImportInput, project_id: str | None) -> None:
    if project_id is None:
        if req.parent_revision is not None:
            error(422, "INVALID_PARENT", "初次导入不能指定父版本。请选择当前项目的追加版本入口。", "parent_revision")
        name = (req.name or "").strip()
        if not name or any(unicodedata.category(c) in {"Cc", "Cs"} for c in name):
            error(422, "INVALID_NAME", "请输入有效的项目名称。", "name")
    else:
        if req.parent_revision is None:
            error(422, "INVALID_PARENT", "追加版本需要明确选择当前父版本。", "parent_revision")
        current = projects.latest_revision(project_id)
        if current["revision"] != req.parent_revision:
            error(409, "STALE_PARENT", "此项目已经有较新版本，请刷新历史后再选择父版本。", "parent_revision")
        if req.name is not None and req.name.strip() != current["name"]:
            error(422, "IMMUTABLE_NAME", "追加版本不能修改项目名称。", "name")


def _same_configuration(candidate: dict, *, mode: str, entry: str | None, service: dict | None) -> bool:
    return all(candidate.get(key) == value for key, value in
               (("mode", mode), ("entry", entry), ("service", service)))


def _history_matches(files: list[dict], content_digest: str, *, mode: str,
                     entry: str | None, service: dict | None) -> tuple[list[dict], int, bool]:
    """Find exact source bytes in current application/owner storage only.

    Query on stored manifest digest, check exact rows, then reverify every
    candidate snapshot actually returned. No other project's raw files, hash
    list, host path, endpoint URL or credentials appear in the response.
    """
    try:
        with closing(connect()) as db:
            # On a new store the same importer schema is initialized, but no
            # actual project or revision row is created by preflight.
            projects._schema(db)
            rows = db.execute("""SELECT metadata_json FROM v2_project_revisions
                WHERE json_extract(metadata_json,'$.content_digest')=?
                ORDER BY created_at DESC,project_id,revision LIMIT ?""",
                (content_digest, _SCAN_MATCH_LIMIT + 1)).fetchall()
    except (sqlite3.Error, OSError):
        error(503, "IMPORT_HISTORY_UNAVAILABLE", "暂时无法核对已导入版本，请稍后重试；没有创建新项目。")
    matches = []
    invalid = 0
    truncated = len(rows) > _SCAN_MATCH_LIMIT
    for raw in rows[:_SCAN_MATCH_LIMIT]:
        try:
            candidate = projects._metadata(raw)
        except (ValueError, TypeError, KeyError, RecursionError):
            invalid += 1
            continue
        if candidate.get("files") != files or candidate.get("content_digest") != content_digest:
            invalid += 1
            continue
        same_config = _same_configuration(candidate, mode=mode, entry=entry, service=service)
        # Empty source digests do not identify a service. Only an exact
        # registered target configuration can be a service-only duplicate.
        if not files and not same_config:
            continue
        if len(matches) >= _HISTORY_LIMIT:
            truncated = True
            break
        try:
            projects.snapshot_root(candidate["project_id"], candidate["revision"])
        except HTTPException as exc:
            if exc.status_code not in (404, 409):
                raise
            invalid += 1
            continue
        matches.append({"project_id": candidate["project_id"], "revision": candidate["revision"],
                        "name": candidate["name"], "same_configuration": same_config})
    return matches, invalid, truncated


def preflight_import(payload: projects.ImportInput | dict[str, Any], project_id: str | None = None) -> dict[str, Any]:
    request = projects._payload(payload)
    _authorize_import_shape(request, project_id)
    service = projects._validate_service(request.service)
    # Same platform-owned stage root and link check as the regular importer.
    # No target directory/host path is accepted. TemporaryDirectory removes
    # all input on success, failure or duplicate; no snapshot rename occurs.
    stage_parent = data_dir() / "v2_projects" / "staging"
    try:
        stage_parent.mkdir(parents=True, exist_ok=True)
        if projects._is_link(stage_parent.parent) or projects._is_link(stage_parent):
            error(409, "INVALID_SNAPSHOT", "临时导入位置异常，请检查本机工作台数据目录。")
        with tempfile.TemporaryDirectory(prefix="preflight-", dir=stage_parent) as directory:
            root = Path(directory)
            stage = projects._Stage(root)
            if request.files is not None:
                stage.folder(request.files)
            if request.zip_base64 is not None:
                stage.archive(request.zip_base64)
            if not stage.files and request.mode != "service":
                error(422, "EMPTY_SNAPSHOT", "过滤无关或敏感文件后没有可导入文件，请重新选择工程。", "files")
            files = sorted(stage.files, key=lambda item: item["path"])
            block = projects._recognize(root, files, request)
            content_digest = projects._content_digest(files)
            matches, invalid, truncated = _history_matches(
                files, content_digest, mode=request.mode, entry=block["entry"], service=service)
            counts = {"retained_files": len(files), "ignored_files": len(stage.ignored),
                      "total_bytes": stage.total_bytes}
            readiness = ("AUTHORIZED_SERVICE_UNTESTED" if request.mode in {"service", "combined"}
                         else "STATIC_ENTRY_READY_UNTESTED" if block["static_ready"] and request.mode == "static"
                         else "SOURCE_ONLY_OR_NOT_READY")
    except OSError:
        error(503, "IMPORT_PREFLIGHT_UNAVAILABLE", "临时导入检查无法完成，请稍后重试；没有创建新项目。")
    # Recheck append identity after potentially expensive staging. Actual
    # subsequent import still reruns all validation in its own transaction.
    _authorize_import_shape(request, project_id)
    return {
        "schema": _SCHEMA, "status": "DUPLICATE_SNAPSHOT" if matches else "READY_TO_IMPORT",
        "content_digest": content_digest, "duplicate_matches": matches,
        "counts": counts, "mode": request.mode, "readiness": readiness,
        "can_run_hint": bool(block["can_run"]), "actual_run": False,
        "requires_explicit_import": True, "target_project_id": project_id,
        "parent_revision": request.parent_revision, "matching_history_limit": _HISTORY_LIMIT,
        "invalid_existing_count": invalid, "history_search_truncated": truncated,
        "source_persisted": False, "target_commands_executed": False, "service_probed": False,
    }


@router.post("/projects/import-preflight")
async def initial_preflight_route(request: Request):
    # Explicitly inherit v2 96MiB bounded streamed JSON read, strict fields,
    # duplicate-key rejection and content-type validation.
    return await run_in_threadpool(preflight_import, await projects._read_request(request))


@router.post("/projects/{project_id}/revisions/import-preflight")
async def append_preflight_route(project_id: str, request: Request):
    return await run_in_threadpool(preflight_import, await projects._read_request(request), project_id)
