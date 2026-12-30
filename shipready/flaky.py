"""Flaky stability summaries and explicit case quarantine in an append-only-audited sidecar DB.

This module never mutates historical runs. Quarantine membership is explicit and
scoped to a fixture or project lineage; BLOCKED / UNVERIFIED runs never count as
flips. Restart survival comes from SQLite in the locked data directory.
"""
from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterable, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .db import ACTIVE, TERMINAL, utc_now

MIN_RUNS = 2
MAX_RUNS = 20
DEFAULT_RUNS = 5
CASE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,99}\Z", re.ASCII)
SCOPE = re.compile(r"(?:good|faulty|project:[0-9a-f]{32})\Z", re.ASCII)
MAX_REASON = 300
DEFAULT_REASON = "该用例已加入隔离，不参与通过或回归判定。"


class QuarantineError(ValueError):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


def valid_case_id(value: object) -> bool:
    return isinstance(value, str) and CASE_ID.fullmatch(value) is not None


def valid_scope(value: object) -> bool:
    return isinstance(value, str) and SCOPE.fullmatch(value) is not None


def clean_reason(value: object, *, fallback: str | None = None) -> str:
    text = value.strip() if isinstance(value, str) else ""
    if not text and fallback is not None:
        return fallback
    if not text or len(text) > MAX_REASON:
        raise QuarantineError(422, f"原因长度须为 1–{MAX_REASON} 个字符。")
    return text


def summarize_runs(
    runs: Iterable[Mapping[str, Any]],
    *,
    case_ids: Iterable[str] | None = None,
    quarantined_ids: Iterable[str] = (),
) -> dict[str, Any]:
    """Compute per-case flip counts over finished runs without overwriting any run.

    Only case-level PASS / FAIL verdicts establish a flip. BLOCKED, UNVERIFIED,
    cancelled runs, or runs missing the case are counted separately.
    """
    run_list = list(runs)
    finished = [run for run in run_list if run.get("status") in TERMINAL]
    by_run: list[tuple[str, str, dict[str, dict[str, Any]]]] = []
    discovered: dict[str, None] = {}
    for run in finished:
        run_id = str(run.get("id") or "")
        run_status = str(run.get("status") or "")
        cases: dict[str, dict[str, Any]] = {}
        raw = run.get("cases")
        if isinstance(raw, list):
            for row in raw:
                if isinstance(row, dict) and valid_case_id(row.get("id")) and row["id"] not in cases:
                    cases[row["id"]] = row
                    discovered.setdefault(row["id"], None)
        by_run.append((run_id, run_status, cases))
    ordered_ids = list(dict.fromkeys(case_ids)) if case_ids is not None else sorted(discovered)
    quarantined = set(quarantined_ids)
    items = []
    for case_id in ordered_ids:
        pass_count = fail_count = blocked_unverified = other_unconfirmed = 0
        sample_run_ids: list[str] = []
        for run_id, run_status, cases in by_run:
            row = cases.get(case_id)
            status = row.get("status") if row else None
            if status in {"PASS", "FAIL"} and run_status != "CANCELLED":
                if status == "PASS":
                    pass_count += 1
                else:
                    fail_count += 1
                sample_run_ids.append(run_id)
            elif status in {"BLOCKED", "UNVERIFIED"} or run_status in {"BLOCKED", "UNVERIFIED"}:
                blocked_unverified += 1
            else:
                other_unconfirmed += 1
        valid_runs = pass_count + fail_count
        items.append({
            "case_id": case_id,
            "pass": pass_count,
            "fail": fail_count,
            "blocked_unverified": blocked_unverified,
            "other_unconfirmed": other_unconfirmed,
            "valid_runs": valid_runs,
            "suspected_flaky": pass_count >= 1 and fail_count >= 1 and valid_runs >= 2,
            "quarantined": case_id in quarantined,
            "sample_run_ids": sample_run_ids[:MAX_RUNS],
        })
    return {
        "runs_finished": len(finished),
        "cases": items,
        "suspected_count": sum(1 for item in items if item["suspected_flaky"]),
        "quarantined_count": sum(1 for item in items if item["quarantined"]),
    }


class FlakyStore:
    def __init__(self, filepath: Path):
        self.filepath = filepath

    @contextmanager
    def _open(self) -> Iterator[sqlite3.Connection]:
        con = sqlite3.connect(self.filepath, timeout=10)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys = ON")
        try:
            with con:
                yield con
        finally:
            con.close()

    def initialize(self) -> None:
        self.filepath.parent.mkdir(parents=True, exist_ok=True)
        with self._open() as con:
            con.execute("PRAGMA journal_mode = WAL")
            con.executescript(
                """
                CREATE TABLE IF NOT EXISTS flaky_quarantines (
                    scope TEXT NOT NULL,
                    case_id TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    sample_run_ids_json TEXT NOT NULL,
                    active INTEGER NOT NULL CHECK(active IN (0, 1)),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    released_at TEXT,
                    PRIMARY KEY(scope, case_id)
                );
                CREATE TABLE IF NOT EXISTS flaky_quarantine_events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    scope TEXT NOT NULL,
                    case_id TEXT NOT NULL,
                    action TEXT NOT NULL CHECK(action IN ('quarantined', 'released')),
                    reason TEXT NOT NULL,
                    sample_run_ids_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS flaky_events_case_idx
                    ON flaky_quarantine_events(scope, case_id, seq);
                CREATE TABLE IF NOT EXISTS flaky_batches (
                    batch_id TEXT PRIMARY KEY,
                    source_run_id TEXT NOT NULL,
                    fixture TEXT NOT NULL,
                    revision TEXT,
                    model_mode TEXT NOT NULL,
                    times INTEGER NOT NULL,
                    case_ids_json TEXT,
                    run_ids_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )

    @staticmethod
    def _quarantine_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "scope": row["scope"],
            "case_id": row["case_id"],
            "reason": row["reason"],
            "sample_run_ids": json.loads(row["sample_run_ids_json"]),
            "active": bool(row["active"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "released_at": row["released_at"],
        }

    def _insert_event(
        self, con: sqlite3.Connection, *, scope: str, case_id: str, action: str,
        reason: str, sample_run_ids: list[str], now: str,
    ) -> None:
        con.execute(
            "INSERT INTO flaky_quarantine_events(scope, case_id, action, reason, sample_run_ids_json, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (scope, case_id, action, reason, json.dumps(sample_run_ids), now),
        )

    def quarantine(
        self, scope: str, case_id: str, *, reason: str, sample_run_ids: list[str],
    ) -> dict[str, Any]:
        if not valid_scope(scope) or not valid_case_id(case_id):
            raise QuarantineError(422, "项目范围或用例编号格式不正确。")
        if not sample_run_ids or len(sample_run_ids) > MAX_RUNS:
            raise QuarantineError(422, "样本运行数量须在 1–20 条之间。")
        reason = clean_reason(reason)
        now = utc_now()
        with self._open() as con:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute(
                "SELECT * FROM flaky_quarantines WHERE scope=? AND case_id=?", (scope, case_id)
            ).fetchone()
            if row is not None and row["active"]:
                raise QuarantineError(409, "该用例已在隔离列表中。")
            sample_json = json.dumps(list(dict.fromkeys(sample_run_ids)))
            if row is None:
                con.execute(
                    "INSERT INTO flaky_quarantines(scope, case_id, reason, sample_run_ids_json, active,"
                    " created_at, updated_at, released_at) VALUES (?, ?, ?, ?, 1, ?, ?, NULL)",
                    (scope, case_id, reason, sample_json, now, now),
                )
            else:
                con.execute(
                    "UPDATE flaky_quarantines SET reason=?, sample_run_ids_json=?, active=1, updated_at=?,"
                    " released_at=NULL WHERE scope=? AND case_id=?",
                    (reason, sample_json, now, scope, case_id),
                )
            self._insert_event(
                con, scope=scope, case_id=case_id, action="quarantined",
                reason=reason, sample_run_ids=list(dict.fromkeys(sample_run_ids)), now=now,
            )
        found = self.get_quarantine(scope, case_id)
        assert found is not None
        return found

    def release(self, scope: str, case_id: str, *, reason: str = "") -> dict[str, Any]:
        if not valid_scope(scope) or not valid_case_id(case_id):
            raise QuarantineError(422, "项目范围或用例编号格式不正确。")
        now = utc_now()
        with self._open() as con:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute(
                "SELECT * FROM flaky_quarantines WHERE scope=? AND case_id=? AND active=1", (scope, case_id)
            ).fetchone()
            if row is None:
                raise QuarantineError(404, "该用例当前不在隔离列表中。")
            con.execute(
                "UPDATE flaky_quarantines SET active=0, updated_at=?, released_at=? WHERE scope=? AND case_id=?",
                (now, now, scope, case_id),
            )
            note = reason.strip()[:MAX_REASON] if reason.strip() else "手动解除隔离。"
            self._insert_event(
                con, scope=scope, case_id=case_id, action="released",
                reason=note, sample_run_ids=json.loads(row["sample_run_ids_json"]), now=now,
            )
        found = self.get_quarantine(scope, case_id)
        assert found is not None
        return found

    def get_quarantine(self, scope: str, case_id: str) -> dict[str, Any] | None:
        with self._open() as con:
            row = con.execute(
                "SELECT * FROM flaky_quarantines WHERE scope=? AND case_id=?", (scope, case_id)
            ).fetchone()
            return self._quarantine_row(row) if row is not None else None

    def list_quarantines(self, scope: str | None = None, *, active_only: bool = True) -> list[dict[str, Any]]:
        sql = "SELECT * FROM flaky_quarantines"
        clauses: list[str] = []
        params: list[Any] = []
        if scope is not None:
            clauses.append("scope=?")
            params.append(scope)
        if active_only:
            clauses.append("active=1")
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY updated_at DESC, case_id"
        with self._open() as con:
            return [self._quarantine_row(row) for row in con.execute(sql, params).fetchall()]

    def quarantine_map(self, scopes: Iterable[str]) -> dict[str, str]:
        """Return active case_id → reason; a quarantined case keeps its first recorded reason."""
        result: dict[str, str] = {}
        for scope in dict.fromkeys(s for s in scopes if s):
            for row in self.list_quarantines(scope, active_only=True):
                result.setdefault(row["case_id"], f"{DEFAULT_REASON}（隔离原因：{row['reason']}）")
        return result

    def events(self, *, scope: str | None = None, case_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        sql = "SELECT * FROM flaky_quarantine_events"
        clauses: list[str] = []
        params: list[Any] = []
        if scope is not None:
            clauses.append("scope=?")
            params.append(scope)
        if case_id is not None:
            clauses.append("case_id=?")
            params.append(case_id)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY seq DESC LIMIT ?"
        params.append(min(max(limit, 1), 200))
        with self._open() as con:
            return [{
                "seq": row["seq"], "scope": row["scope"], "case_id": row["case_id"],
                "action": row["action"], "reason": row["reason"],
                "sample_run_ids": json.loads(row["sample_run_ids_json"]), "created_at": row["created_at"],
            } for row in con.execute(sql, params).fetchall()]

    def create_batch(
        self, *, batch_id: str, source_run_id: str, fixture: str, revision: str | None,
        model_mode: str, times: int, case_ids: list[str] | None, first_run_id: str,
    ) -> dict[str, Any]:
        with self._open() as con:
            con.execute(
                "INSERT INTO flaky_batches(batch_id, source_run_id, fixture, revision, model_mode, times,"
                " case_ids_json, run_ids_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (batch_id, source_run_id, fixture, revision, model_mode, times,
                 json.dumps(case_ids) if case_ids is not None else None, json.dumps([first_run_id]), utc_now()),
            )
        found = self.get_batch(batch_id)
        assert found is not None
        return found

    def append_batch_run(self, batch_id: str, run_id: str) -> None:
        with self._open() as con:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute("SELECT run_ids_json FROM flaky_batches WHERE batch_id=?", (batch_id,)).fetchone()
            if row is None:
                return
            ids = json.loads(row["run_ids_json"])
            if run_id not in ids:
                ids.append(run_id)
            con.execute("UPDATE flaky_batches SET run_ids_json=? WHERE batch_id=?", (json.dumps(ids), batch_id))

    def get_batch(self, batch_id: str) -> dict[str, Any] | None:
        with self._open() as con:
            row = con.execute("SELECT * FROM flaky_batches WHERE batch_id=?", (batch_id,)).fetchone()
            if row is None:
                return None
            return {
                "batch_id": row["batch_id"], "source_run_id": row["source_run_id"],
                "fixture": row["fixture"], "revision": row["revision"], "model_mode": row["model_mode"],
                "times": row["times"], "case_ids": json.loads(row["case_ids_json"]) if row["case_ids_json"] else None,
                "run_ids": json.loads(row["run_ids_json"]), "created_at": row["created_at"],
            }
