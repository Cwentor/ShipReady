"""Local human organization of immutable, revision-bound feature candidates.

Only display labels and leaf-to-existing-module ownership can change. Automatic
labels, source identity, original hierarchy, execution plans and test evidence
remain untouched. A null override restores the automatic value. History is
append-only and a stale edit cannot overwrite a newer edit.
"""
from __future__ import annotations

from contextlib import closing
import json
import re
import sqlite3
import unicodedata

from fastapi import APIRouter, Request, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from .v2_common import connect, error, utc_now
from .v2_projects import _object_pairs, _reject_query, get_revision

router = APIRouter()
_FEATURE_ID = re.compile(r"ft_[0-9a-f]{32}\Z", re.ASCII)
_SCHEMA = "shipready.feature-label.v1"
_MAX_NOTE = 120
_HISTORY_LIMIT = 200


class FeatureLabelEdit(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    expected_version: int = Field(ge=0, le=1_000_000)
    manual_label: str | None
    manual_parent: str | None


def _id(value: str) -> str:
    if not isinstance(value, str) or not _FEATURE_ID.fullmatch(value):
        error(422, "FEATURE_LABEL_ID_INVALID", "请重新选择当前版本中的功能。", "feature_id")
    return value


def _label(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = unicodedata.normalize("NFC", value.strip())
    if (not normalized or len(normalized) > _MAX_NOTE
            or any(unicodedata.category(c) in {"Cc", "Cf", "Cs"} for c in value)):
        error(422, "FEATURE_LABEL_INVALID", "功能名称需为1至120个可见字符；恢复自动名称请选择重置。", "manual_label")
    return normalized


def _schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS v6_feature_label_history (
        project_id TEXT NOT NULL, revision TEXT NOT NULL, feature_id TEXT NOT NULL,
        version INTEGER NOT NULL, manual_label TEXT, manual_parent TEXT, updated_at TEXT NOT NULL,
        PRIMARY KEY(project_id,revision,feature_id,version)
    )""")
    db.commit()


def _table_present(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='v6_feature_label_history'").fetchone() is not None


def _latest(db, key):
    return db.execute("""SELECT version,manual_label,manual_parent,updated_at
        FROM v6_feature_label_history WHERE project_id=? AND revision=? AND feature_id=?
        ORDER BY version DESC LIMIT 1""", key).fetchone() if _table_present(db) else None


def _default():
    return {"version": 0, "manual_label": None, "manual_parent": None, "updated_at": None}


def load_label_overrides(project_id: str, revision: str) -> dict[str, dict]:
    """One bounded scoped read; never create a table on feature-tree GET."""
    try:
        with closing(connect()) as db:
            if not _table_present(db):
                return {}
            rows = db.execute("""SELECT h.feature_id,h.version,h.manual_label,h.manual_parent,h.updated_at
                FROM v6_feature_label_history h JOIN (
                    SELECT feature_id,MAX(version) AS version
                    FROM v6_feature_label_history WHERE project_id=? AND revision=? GROUP BY feature_id
                ) latest ON h.feature_id=latest.feature_id AND h.version=latest.version
                WHERE h.project_id=? AND h.revision=?""",
                (project_id, revision, project_id, revision)).fetchall()
        return {row["feature_id"]: {key: row[key] for key in _default()} for row in rows}
    except (sqlite3.Error, OSError):
        error(503, "FEATURE_LABELS_UNAVAILABLE", "本机功能名称记录暂时不可读；请稍后重试，不会覆盖已有标注。")


def _annotate(node: dict, parent: str | None, records: dict[str, dict],
              known_modules: set[str] | None = None) -> dict:
    row = records.get(node["id"], _default())
    # Self-parent and module-parent cannot have been written by this API.
    # Fail closed on unexpected stored shapes rather than creating cycles.
    manual_parent = row.get("manual_parent")
    if manual_parent is not None and (
        node.get("kind") != "feature" or manual_parent == node["id"]
        or not isinstance(manual_parent, str) or not _FEATURE_ID.fullmatch(manual_parent)
    ):
        error(409, "FEATURE_LABEL_HISTORY_INVALID", "功能归属记录异常；请保留项目并重新检查本机记录。")
    manual_label = row.get("manual_label")
    if manual_label is not None and not isinstance(manual_label, str):
        error(409, "FEATURE_LABEL_HISTORY_INVALID", "功能名称记录异常；不会覆盖已有记录。")
    available = (manual_parent in known_modules if known_modules is not None and manual_parent is not None else None)
    return {
        **node,
        "auto_label": node["label"], "auto_parent": parent,
        "manual_label": manual_label, "manual_parent": manual_parent,
        "effective_label": manual_label if manual_label is not None else node["label"],
        "effective_parent": manual_parent if manual_parent is not None and available is not False else parent,
        "manual_parent_available": available,
        "label_version": row["version"], "label_updated_at": row["updated_at"],
        "manual_organization": "DISPLAY_ONLY",
        "children": [_annotate(child, node["id"], records, known_modules) for child in node.get("children", [])],
    }


def annotate_feature_nodes(project_id: str, revision: str, nodes: list[dict], *, all_modules: bool = False) -> list[dict]:
    """Preserve original tree and exact source IDs; add only display metadata."""
    records = load_label_overrides(project_id, revision)
    known = {node["id"] for node in nodes if node["kind"] == "module"} if all_modules else None
    return [_annotate(node, None, records, known) for node in nodes]


def _automatic_tree(project_id: str, revision: str, scope: str) -> dict:
    # Lazy import: tree annotates through this module, but exact identity
    # resolution deliberately omits manual labels and recursion.
    from .v6_feature_tree import get_feature_tree
    return get_feature_tree(project_id, revision, scope, _apply_manual_labels=False)


def _resolve(project_id: str, revision: str, feature_id: str) -> tuple[dict, str | None]:
    # A known ID can reflect a previous narrowed-by-file scan even when beyond
    # the full global symbol budget. Use the original exact feature resolver.
    tree = _automatic_tree(project_id, revision, "feature:" + _id(feature_id))
    for module in tree["nodes"]:
        if module["id"] == feature_id:
            return module, None
        for feature in module.get("children", []):
            if feature["id"] == feature_id:
                return feature, module["id"]
    error(404, "FEATURE_LABEL_TARGET_NOT_FOUND", "功能不属于当前项目或版本，请刷新功能树。", "feature_id")


def _parent_choices(project_id, revision, node, records):
    if node["kind"] != "feature":
        return []
    # Only existing automatic modules are valid ownership targets; no new
    # synthetic module, arbitrary path, leaf parent or root nesting.
    tree = _automatic_tree(project_id, revision, "all")
    return [{"id": module["id"], "path": module["path"],
             "auto_label": module["label"],
             "label": records.get(module["id"], {}).get("manual_label") or module["label"]}
            for module in tree["nodes"] if module["kind"] == "module"]


def _dto(project_id, revision, node, parent, row, parent_choices):
    annotated = _annotate({**node, "children": []}, parent, {node["id"]: row},
                          {choice["id"] for choice in parent_choices} if node["kind"] == "feature" else None)
    return {
        "schema": _SCHEMA, "project_id": project_id, "revision": revision,
        "feature_id": node["id"], "kind": node["kind"],
        "auto_label": annotated["auto_label"], "auto_parent": annotated["auto_parent"],
        "manual_label": annotated["manual_label"], "manual_parent": annotated["manual_parent"],
        "effective_label": annotated["effective_label"], "effective_parent": annotated["effective_parent"],
        "manual_parent_available": annotated["manual_parent_available"],
        "version": row["version"], "updated_at": row["updated_at"], "parent_choices": parent_choices,
        "record_kind": "MANUAL_DISPLAY_ORGANIZATION", "alters_source": False,
        "alters_execution_scope": False,
    }


def get_feature_label(project_id: str, revision: str, feature_id: str) -> dict:
    node, parent = _resolve(project_id, revision, feature_id)
    records = load_label_overrides(project_id, revision)
    return _dto(project_id, revision, node, parent, records.get(feature_id, _default()),
                _parent_choices(project_id, revision, node, records))


def put_feature_label(project_id: str, revision: str, feature_id: str, payload: FeatureLabelEdit | dict) -> dict:
    if not isinstance(payload, FeatureLabelEdit):
        try:
            payload = FeatureLabelEdit.model_validate(payload)
        except ValueError:
            error(422, "FEATURE_LABEL_EDIT_INVALID", "编辑需要当前记录版本、手工名称和归属（可为空）。")
    node, auto_parent = _resolve(project_id, revision, feature_id)
    label = _label(payload.manual_label)
    parent = payload.manual_parent
    if parent is not None:
        _id(parent)
        if node["kind"] != "feature" or parent == feature_id:
            error(422, "FEATURE_LABEL_PARENT_INVALID", "只能将功能归到本版本已有的模块，不能给模块设置父节点。", "manual_parent")
        try:
            destination, _ = _resolve(project_id, revision, parent)
        except HTTPException as exc:
            if exc.status_code == 404:
                error(422, "FEATURE_LABEL_PARENT_INVALID", "归属模块不在本项目当前版本，请重新选择。", "manual_parent")
            raise
        if destination["kind"] != "module":
            error(422, "FEATURE_LABEL_PARENT_INVALID", "只能选择模块作为功能归属，不能选择另一个功能。", "manual_parent")
        if parent == auto_parent:
            parent = None
    # Resolve display choices before the write. A parser/storage failure
    # after commit must not make a successful edit look unsaved to the user.
    choices = _parent_choices(project_id, revision, node, load_label_overrides(project_id, revision))
    key = (project_id, revision, feature_id)
    try:
        with closing(connect()) as db:
            _schema(db)
            db.execute("BEGIN IMMEDIATE")
            current = _latest(db, key)
            version = current["version"] if current else 0
            if version != payload.expected_version:
                error(409, "FEATURE_LABEL_STALE", "此名称或归属已有较新记录；重新读取后再编辑。", "expected_version")
            # A repeated no-op does not create duplicate history. Restoring a
            # previously active override appends a null record, never deletes.
            previous = dict(current) if current else _default()
            if previous["manual_label"] == label and previous["manual_parent"] == parent:
                db.commit()
                record = previous
            else:
                if version >= 1_000_000:
                    error(409, "FEATURE_LABEL_VERSION_LIMIT", "此功能标注版本已达上限；原历史保留。")
                record = {"version": version + 1, "manual_label": label, "manual_parent": parent,
                          "updated_at": utc_now()}
                db.execute("INSERT INTO v6_feature_label_history VALUES (?,?,?,?,?,?,?)",
                           (*key, record["version"], label, parent, record["updated_at"]))
                db.commit()
    except (sqlite3.Error, OSError):
        error(503, "FEATURE_LABELS_UNAVAILABLE", "本机功能名称记录无法保存；请稍后重试，原记录未覆盖。")
    # The edited row itself is the committed version, not a racing newer value.
    return _dto(project_id, revision, node, auto_parent, record, choices)


@router.get("/projects/{project_id}/revisions/{revision}/feature-labels/{feature_id}")
def get_feature_label_route(project_id: str, revision: str, feature_id: str, request: Request):
    _reject_query(request)
    return get_feature_label(project_id, revision, feature_id)


@router.put("/projects/{project_id}/revisions/{revision}/feature-labels/{feature_id}")
async def put_feature_label_route(project_id: str, revision: str, feature_id: str, request: Request):
    _reject_query(request)
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        error(415, "FEATURE_LABEL_CONTENT_TYPE", "功能标注需要 JSON 请求。")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 4096:
            error(413, "FEATURE_LABEL_EDIT_LIMIT", "功能标注请求过大。")
        raw.extend(chunk)
    try:
        payload = json.loads(raw.decode("utf-8"), object_pairs_hook=_object_pairs)
        edit = FeatureLabelEdit.model_validate(payload)
    except (ValueError, UnicodeError, RecursionError):
        error(422, "FEATURE_LABEL_EDIT_INVALID", "编辑需要当前记录版本、合法名称和归属（可为空）。")
    return await run_in_threadpool(put_feature_label, project_id, revision, feature_id, edit)


@router.get("/projects/{project_id}/revisions/{revision}/feature-labels/{feature_id}/history")
def feature_label_history_route(project_id: str, revision: str, feature_id: str, request: Request):
    _reject_query(request)
    _id(feature_id)
    get_revision(project_id, revision)
    try:
        with closing(connect()) as db:
            if _table_present(db):
                key = (project_id, revision, feature_id)
                rows = db.execute("""SELECT version,manual_label,manual_parent,updated_at
                    FROM v6_feature_label_history WHERE project_id=? AND revision=? AND feature_id=?
                    ORDER BY version DESC LIMIT ?""", (*key, _HISTORY_LIMIT)).fetchall()
                # A parser change may make an old feature unavailable.
                # Its prior human records are still preserved and viewable.
                count = db.execute("""SELECT COUNT(*) FROM v6_feature_label_history
                    WHERE project_id=? AND revision=? AND feature_id=?""", key).fetchone()[0]
            else:
                rows, count = [], 0
    except (sqlite3.Error, OSError):
        error(503, "FEATURE_LABELS_UNAVAILABLE", "本机功能名称历史暂时不可读。")
    try:
        _resolve(project_id, revision, feature_id)
        available = True
    except HTTPException as exc:
        if exc.status_code != 404 or not count:
            raise
        available = False
    return {"schema": _SCHEMA, "project_id": project_id, "revision": revision,
            "feature_id": feature_id, "rows": [dict(row) for row in rows],
            "total_count": count, "history_limit": _HISTORY_LIMIT,
            "target_available": available, "alters_source": False}
