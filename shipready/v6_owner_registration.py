"""Default-off, local controller registration for fixed V6 owner tasks.

This is an authorization gate, not execution proof or a new V4 keyed lane.
Only trusted app startup supplies the independent sealed readers, exact current
scope resolver, persistent one-use lease authority, and local async driver.
There is deliberately no HTTP registration, program path, command, credential,
selector, report upload, automatic process launch, or model-call interface.
"""
from __future__ import annotations

import asyncio
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import re
import sqlite3
from threading import RLock
from typing import Any, Awaitable, Callable
from uuid import uuid4

from .observation_contract import canonical, digest_valid, identifier
from .owner_target import ISOLATION_CHECKS, OwnerRefused, Reader, _read
from .v2_common import connect, data_dir, request_scope

APPROVAL_SCHEMA = "shipready.v6-owner-task-approval/v1"
QUALIFICATION_SCHEMA = "shipready.v6-owner-task-qualification/v1"
CHECK_SCHEMA = "shipready.v6-owner-task-isolation-check/v1"
SCOPE_FIELDS = ("project_id", "revision", "case_id", "case_version",
                "plan_digest", "rule_digest", "target_build")
PUBLIC_SELECTION_FIELDS = frozenset({"registration_id", "project_id", "revision",
                                    "case_id", "case_version", "role_ref",
                                    "confirm_isolated_target"})
TASK_PHASES = {
    "DETAIL_RACE": ("CTRL_DISTINCT", "CTRL_SAME", "A_OLD_SUCCESS", "A_OLD_FAILURE",
                    "S_OLD_SUCCESS", "S_OLD_FAILURE", "CURRENT_FAILURE"),
    "SAME_ID_DELAYED_RESPONSE": ("S_OLD_SUCCESS",),
    "ORDINARY_JOURNEY": ("BEFORE", "LOGIN", "CREATE", "AFTER", "DETAIL", "REFRESH",
                         "REFRESHED", "LOGOUT", "RELOGIN", "RELOGIN_DETAIL",
                         "RELOGIN_READBACK", "READ_ONLY_LOGIN", "READ_ONLY_VIEW",
                         "DENIED_WRITE"),
}
QUALIFICATION_CHECKS = ISOLATION_CHECKS | {"fixed_role_verified", "fresh_exclusive_test_database"}
_BINDING_FIELDS = ("target_ref", "role_ref", "environment_ref", "database_ref", "runner_digest", "task_kind")
_APPROVAL_FIELDS = {"schema", "approval_ref", "scope", *_BINDING_FIELDS,
                    "qualification_ref", "mode", "not_before", "expires_at"}
_QUAL_FIELDS = {"schema", "qualification_ref", "approval_ref", "approval_digest",
                "scope", *_BINDING_FIELDS, "mode", "captured_at", "expires_at", "checks"}
_CHECK_FIELDS = {"schema", "qualification_ref", "approval_digest", "target_build",
                 "target_ref", "role_ref", "environment_ref", "database_ref",
                 "runner_digest", "mode", "check", "result", "captured_at"}
_MAX_REGISTRATIONS = 128


class OwnerTaskRefused(ValueError):
    """Safe fixed refusal, never echoes caller material."""


def _require(condition: Any, reason: str) -> None:
    if condition is not True:
        raise OwnerTaskRefused(reason)


def _opaque(value: Any, prefix: str) -> bool:
    return isinstance(value, str) and re.fullmatch(prefix + r"_[0-9a-f]{32}", value, re.ASCII) is not None


def _timestamp(value: Any) -> datetime:
    if not isinstance(value, str) or len(value) > 45:
        raise OwnerTaskRefused("OWNER_TASK_CLOCK_INVALID")
    try:
        instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
        _require(instant.tzinfo is not None, "OWNER_TASK_CLOCK_INVALID")
        return instant.astimezone(timezone.utc)
    except (TypeError, ValueError):
        raise OwnerTaskRefused("OWNER_TASK_CLOCK_INVALID") from None


def _clock(clock: Callable[[], datetime]) -> datetime:
    try:
        instant = clock()
        _require(isinstance(instant, datetime) and instant.tzinfo is not None, "OWNER_TASK_CLOCK_INVALID")
        return instant.astimezone(timezone.utc)
    except Exception:
        raise OwnerTaskRefused("OWNER_TASK_CLOCK_INVALID") from None


def _utc(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _exact(a: Any, b: Any) -> bool:
    # Distinguish True from 1, preserve every digest field, reject extras.
    try:
        return canonical(a) == canonical(b)
    except (TypeError, ValueError, OverflowError, RecursionError):
        return False


def _ref(value: Any) -> bool:
    return (type(value) is dict and set(value) == {"evidence_id", "evidence_digest"}
            and identifier(value["evidence_id"]) and digest_valid(value["evidence_digest"]))


def _sealed(reader: Reader, ref: str, kind: str, expected: str | None = None) -> tuple[dict, str]:
    try:
        return _read(reader, ref, kind, expected)
    except OwnerRefused:
        raise OwnerTaskRefused("OWNER_TASK_TRUSTED_EVIDENCE_UNVERIFIED") from None


@dataclass(frozen=True)
class OwnerTaskScope:
    project_id: str
    revision: str
    case_id: str
    case_version: int
    plan_digest: str
    rule_digest: str
    target_build: str

    @classmethod
    def parse(cls, raw: Any) -> "OwnerTaskScope":
        _require(type(raw) is dict and set(raw) == set(SCOPE_FIELDS), "OWNER_TASK_SCOPE_INVALID")
        _require(_opaque(raw["project_id"], "project") and _opaque(raw["revision"], "rev")
                 and _opaque(raw["case_id"], "case") and type(raw["case_version"]) is int
                 and 1 <= raw["case_version"] <= 1_000_000
                 and all(digest_valid(raw[k]) for k in ("plan_digest", "rule_digest", "target_build")),
                 "OWNER_TASK_SCOPE_INVALID")
        return cls(**raw)

    def as_dict(self) -> dict:
        return {k: getattr(self, k) for k in SCOPE_FIELDS}


@dataclass(frozen=True)
class OwnerTaskBinding:
    """Private trusted adapter binding. Never serialize through a public route."""
    registration_id: str
    scope: OwnerTaskScope
    approval_ref: str
    approval_digest: str
    qualification_ref: str
    qualification_digest: str
    target_ref: str
    role_ref: str
    environment_ref: str
    database_ref: str
    runner_digest: str
    task_kind: str
    mode: str
    expires_at: datetime

    @property
    def phases(self) -> tuple[str, ...]:
        return TASK_PHASES[self.task_kind]

    def expected_current_identity(self) -> dict:
        """Expected identity shape; actual local reader must recompute, not echo."""
        return {
            "scope": self.scope.as_dict(), **{k: getattr(self, k) for k in _BINDING_FIELDS},
            "qualification_digest": self.qualification_digest, "mode": self.mode,
            "case_approved": True, "isolation_active": True,
        }


@dataclass(frozen=True)
class OwnerTaskLease:
    """One immutable claim; local lease authority must persist consumption."""
    binding: OwnerTaskBinding
    run_id: str

    @property
    def database_ref(self) -> str:
        return self.binding.database_ref


class OwnerTaskLeaseLedger:
    """Concrete startup-only persistent claim ledger in ShipReady's own store.

    It does not open, initialize, copy, or change the *target* database. Its
    input is only a local opaque DB identity and immutable lease digest. A
    consumed alias is never released or reused, including after app restart.
    The trusted installer must allocate a new actual test DB and identity for
    a genuinely new run. Capture the service storage context at construction;
    no caller path or public reset interface is accepted.
    """

    def __init__(self):
        self._directory = data_dir()

    @staticmethod
    def _digest(lease: OwnerTaskLease) -> str:
        if type(lease) is not OwnerTaskLease or type(lease.binding) is not OwnerTaskBinding:
            raise ValueError("OWNER_TASK_DATABASE_LEASE_INVALID")
        binding = lease.binding
        return sha256(canonical({
            "run_id": lease.run_id, "registration_id": binding.registration_id,
            "scope": binding.scope.as_dict(), **{k: getattr(binding, k) for k in _BINDING_FIELDS},
            "approval_digest": binding.approval_digest, "qualification_digest": binding.qualification_digest,
            "mode": binding.mode, "expires_at": _utc(binding.expires_at),
        })).hexdigest()

    def claim(self, lease: OwnerTaskLease) -> bool:
        try:
            seal = self._digest(lease)
            with request_scope(self._directory), closing(connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("""CREATE TABLE IF NOT EXISTS v6_owner_task_leases (
                    database_ref TEXT PRIMARY KEY, run_id TEXT NOT NULL UNIQUE,
                    claim_digest TEXT NOT NULL
                )""")
                db.execute("INSERT INTO v6_owner_task_leases VALUES (?, ?, ?)",
                           (lease.database_ref, lease.run_id, seal))
            return True
        except (sqlite3.Error, ValueError, OSError, TypeError, AttributeError):
            return False

    def verify(self, lease: OwnerTaskLease) -> bool:
        try:
            seal = self._digest(lease)
            with request_scope(self._directory), closing(connect()) as db:
                row = db.execute(
                    "SELECT run_id,claim_digest FROM v6_owner_task_leases WHERE database_ref=?",
                    (lease.database_ref,)).fetchone()
            return row is not None and row["run_id"] == lease.run_id and row["claim_digest"] == seal
        except (sqlite3.Error, ValueError, OSError, TypeError, AttributeError):
            return False


@dataclass(frozen=True)
class OwnerTaskDispatch:
    """Only the pre-approved local driver receives capability aliases.

    The local driver must call recheck immediately before each target action
    and stop on refusal. Never use these opaque refs as filesystem/URL input.
    The gate additionally checks immediately before and after its await.
    """
    binding: OwnerTaskBinding
    run_id: str
    phase: str
    phase_index: int
    recheck: Callable[[], None]


ScopeReader = Callable[[OwnerTaskBinding], dict | None]
LeaseClaim = Callable[[OwnerTaskLease], bool]
LeaseVerify = Callable[[OwnerTaskLease], bool]
Driver = Callable[[OwnerTaskDispatch], Awaitable[dict]]


@dataclass
class _Registration:
    binding: OwnerTaskBinding
    state: str = "REGISTERED"
    reason: str | None = None


def _read_binding(approval_reader: Reader, qualification_reader: Reader,
                  approval_ref: str, approval_digest: str, now: datetime,
                  *, registration_id: str, qualification_digest: str | None = None) -> OwnerTaskBinding:
    approval, actual_approval = _sealed(approval_reader, approval_ref, "v6_owner_task_approval", approval_digest)
    _require(set(approval) == _APPROVAL_FIELDS and approval["schema"] == APPROVAL_SCHEMA
             and approval["approval_ref"] == approval_ref, "OWNER_TASK_APPROVAL_INVALID")
    scope = OwnerTaskScope.parse(approval["scope"])
    _require(_opaque(approval["target_ref"], "target") and _opaque(approval["role_ref"], "role")
             and _opaque(approval["environment_ref"], "env") and _opaque(approval["database_ref"], "db")
             and _opaque(approval["qualification_ref"], "qual") and digest_valid(approval["runner_digest"])
             and isinstance(approval["task_kind"], str) and approval["task_kind"] in TASK_PHASES
             and approval["mode"] in ("LIVE", "SYNTHETIC"), "OWNER_TASK_APPROVAL_INVALID")
    start, end = _timestamp(approval["not_before"]), _timestamp(approval["expires_at"])
    _require(start <= now < end and end - start <= timedelta(hours=2), "OWNER_TASK_APPROVAL_EXPIRED")
    qualification, actual_qual = _sealed(qualification_reader, approval["qualification_ref"],
                                        "v6_owner_task_qualification", qualification_digest)
    _require(set(qualification) == _QUAL_FIELDS and qualification["schema"] == QUALIFICATION_SCHEMA
             and qualification["qualification_ref"] == approval["qualification_ref"]
             and qualification["approval_ref"] == approval_ref
             and qualification["approval_digest"] == actual_approval
             and all(_exact(qualification[k], approval[k]) for k in ("scope", *_BINDING_FIELDS, "mode")),
             "OWNER_TASK_QUALIFICATION_SCOPE_MISMATCH")
    captured, qual_end = _timestamp(qualification["captured_at"]), _timestamp(qualification["expires_at"])
    _require(start <= captured <= now < qual_end <= end and qual_end-captured <= timedelta(minutes=20),
             "OWNER_TASK_QUALIFICATION_EXPIRED")
    checks = qualification["checks"]
    _require(type(checks) is dict and set(checks) == QUALIFICATION_CHECKS
             and all(_ref(ref) for ref in checks.values())
             and len({r["evidence_id"] for r in checks.values()}) == len(checks),
             "OWNER_TASK_ISOLATION_CHECKS_MISSING")
    result = "OBSERVED_PASS" if approval["mode"] == "LIVE" else "CONTRACT_DRILL_ONLY"
    for check, ref in checks.items():
        observed, _ = _sealed(qualification_reader, ref["evidence_id"],
                              "v6_owner_task_isolation_check", ref["evidence_digest"])
        _require(set(observed) == _CHECK_FIELDS and observed["schema"] == CHECK_SCHEMA
                 and observed["qualification_ref"] == approval["qualification_ref"]
                 and observed["approval_digest"] == actual_approval
                 and observed["target_build"] == scope.target_build
                 and all(_exact(observed[k], approval[k]) for k in ("target_ref", "role_ref",
                     "environment_ref", "database_ref", "runner_digest", "mode"))
                 and observed["check"] == check and observed["result"] == result
                 and start <= _timestamp(observed["captured_at"]) <= captured,
                 "OWNER_TASK_ISOLATION_CHECK_UNVERIFIED")
    return OwnerTaskBinding(registration_id=registration_id, scope=scope,
                            approval_ref=approval_ref, approval_digest=actual_approval,
                            qualification_ref=approval["qualification_ref"], qualification_digest=actual_qual,
                            **{k: approval[k] for k in _BINDING_FIELDS}, mode=approval["mode"],
                            expires_at=qual_end)


class OwnerTaskRegistry:
    """A bounded local startup registry; no binding is installed by default.

    LIVE here means a sealed, independently attested eligibility candidate,
    *never* verified execution. Driver references still require role04's
    independent actual-browser/readback verifier. SYNTHETIC cannot provide
    LIVE evidence, even when all synthetic control phases run successfully.
    """
    def __init__(self, *, approval_reader: Reader | None = None,
                 qualification_reader: Reader | None = None,
                 scope_reader: ScopeReader | None = None,
                 lease_claim: LeaseClaim | None = None, lease_verify: LeaseVerify | None = None,
                 driver: Driver | None = None, clock: Callable[[], datetime] | None = None):
        self._approval_reader, self._qualification_reader = approval_reader, qualification_reader
        self._scope_reader, self._lease_claim, self._lease_verify = scope_reader, lease_claim, lease_verify
        self._driver = driver
        self._clock = clock if clock is not None else lambda: datetime.now(timezone.utc)
        self._configured = all(callable(fn) for fn in (
            approval_reader, qualification_reader, scope_reader, lease_claim, lease_verify, driver, self._clock))
        self._lock = RLock()
        self._registrations: dict[str, _Registration] = {}
        self._approvals: dict[str, str] = {}
        self._database_refs: set[str] = set()
        self._run_ids: set[str] = set()

    def _recheck_binding(self, binding: OwnerTaskBinding) -> None:
        _require(self._configured, "OWNER_TASK_CONTROLLER_UNAVAILABLE")
        now = _clock(self._clock)
        refreshed = _read_binding(self._approval_reader, self._qualification_reader, binding.approval_ref,
                                  binding.approval_digest, now, registration_id=binding.registration_id,
                                  qualification_digest=binding.qualification_digest)
        _require(refreshed == binding, "OWNER_TASK_BINDING_CHANGED")
        try:
            current = self._scope_reader(binding)
            _require(_exact(current, binding.expected_current_identity()), "OWNER_TASK_CURRENT_SCOPE_CHANGED")
        except OwnerTaskRefused:
            raise
        except Exception:
            raise OwnerTaskRefused("OWNER_TASK_CURRENT_SCOPE_UNVERIFIED") from None

    def register(self, approval_ref: str, approval_digest: str) -> dict:
        """Trusted startup only. No raw credentials, paths or approval JSON."""
        _require(self._configured, "OWNER_TASK_CONTROLLER_UNAVAILABLE")
        _require(_opaque(approval_ref, "approval") and digest_valid(approval_digest), "OWNER_TASK_APPROVAL_INVALID")
        with self._lock:
            previous = self._approvals.get(approval_ref)
            if previous:
                row = self._registrations[previous]
                _require(row.binding.approval_digest == approval_digest, "OWNER_TASK_APPROVAL_CHANGED")
                return self._public(row)
            _require(len(self._registrations) < _MAX_REGISTRATIONS, "OWNER_TASK_REGISTRY_LIMIT")
            binding = _read_binding(self._approval_reader, self._qualification_reader, approval_ref,
                                    approval_digest, _clock(self._clock),
                                    registration_id="own6_" + uuid4().hex)
            _require(binding.database_ref not in self._database_refs, "OWNER_TASK_DATABASE_ALREADY_REGISTERED")
            self._recheck_binding(binding)
            row = _Registration(binding)
            self._registrations[binding.registration_id] = row
            self._approvals[approval_ref] = binding.registration_id
            # A fresh local DB is enrolled for one registration only.
            self._database_refs.add(binding.database_ref)
            return self._public(row)

    def _public(self, row: _Registration) -> dict:
        binding = row.binding
        try:
            expired = _clock(self._clock) >= binding.expires_at
        except OwnerTaskRefused:
            expired = True
        state = "EXPIRED" if expired and row.state == "REGISTERED" else row.state
        return {
            "registration_id": binding.registration_id, **binding.scope.as_dict(),
            "role_ref": binding.role_ref, "task_kind": binding.task_kind,
            "mode": "SYNTHETIC" if binding.mode == "SYNTHETIC" else "LIVE_CANDIDATE",
            "status": state, "expires_at": _utc(binding.expires_at), "reason_code": row.reason,
            "phase_count": len(binding.phases), "requires_fresh_recheck": True,
            "formal_owner_live": False, "independent_execution_verified": False,
        }

    def list_available(self, project_id: str, revision: str) -> list[dict]:
        """Read-only scoped metadata; no qualification bytes or private refs."""
        _require(_opaque(project_id, "project") and _opaque(revision, "rev"), "OWNER_TASK_SCOPE_INVALID")
        with self._lock:
            return [self._public(row) for row in self._registrations.values()
                    if row.binding.scope.project_id == project_id and row.binding.scope.revision == revision]

    def get_status(self) -> dict:
        with self._lock:
            available = sum(self._public(row)["status"] == "REGISTERED" for row in self._registrations.values())
            return {"status": "REGISTERED_RECHECK_REQUIRED" if available else "BLOCKED",
                    "reason_code": None if available else
                       ("OWNER_TASK_NO_MATCHING_REGISTRATION" if self._configured else "OWNER_TASK_CONTROLLER_UNAVAILABLE"),
                    "configured": self._configured, "available_count": available, "formal_owner_live": False,
                    "independent_execution_verified": False}

    def begin(self, payload: dict, *, server_scope: dict, run_id: str,
              cancelled: Callable[[], bool] | None = None) -> "OwnerTaskSession":
        """Public *selection* only. App supplies verified pinned server scope.

        The local lease authority must durably and atomically deny duplicate
        database claims across process restarts. An ambiguous or failed claim
        burns this process's registration; the controller never auto-retries.
        """
        _require(type(payload) is dict and set(payload) == PUBLIC_SELECTION_FIELDS,
                 "OWNER_TASK_REQUEST_INVALID")
        _require(_opaque(payload["registration_id"], "own6") and _opaque(payload["role_ref"], "role")
                 and payload["confirm_isolated_target"] is True
                 and _opaque(run_id, "run") and (cancelled is None or callable(cancelled)),
                 "OWNER_TASK_REQUEST_INVALID")
        scope = OwnerTaskScope.parse(server_scope)
        _require(_exact({k: payload[k] for k in SCOPE_FIELDS[:4]},
                        {k: getattr(scope, k) for k in SCOPE_FIELDS[:4]}), "OWNER_TASK_SCOPE_MISMATCH")
        _require(self._configured, "OWNER_TASK_CONTROLLER_UNAVAILABLE")
        with self._lock:
            row = self._registrations.get(payload["registration_id"])
            _require(row is not None, "OWNER_TASK_REGISTRATION_NOT_FOUND")
            binding = row.binding
            _require(row.state == "REGISTERED" and run_id not in self._run_ids, "OWNER_TASK_ALREADY_USED")
            _require(binding.scope == scope and binding.role_ref == payload["role_ref"],
                     "OWNER_TASK_SCOPE_MISMATCH")
            _require(not _is_cancelled(cancelled), "OWNER_TASK_CANCELLED")
            self._recheck_binding(binding)
            # Never retry a lease claim after an uncertain outcome.
            row.state = "CLAIMING"
            self._run_ids.add(run_id)
            claim = OwnerTaskLease(binding, run_id)
            try:
                _require(self._lease_claim(claim) is True and self._lease_verify(claim) is True,
                         "OWNER_TASK_DATABASE_LEASE_UNVERIFIED")
                _require(not _is_cancelled(cancelled), "OWNER_TASK_CANCELLED")
                self._recheck_binding(binding)
            except OwnerTaskRefused as exc:
                row.state, row.reason = "BLOCKED", str(exc)
                raise
            except Exception:
                row.state, row.reason = "BLOCKED", "OWNER_TASK_DATABASE_LEASE_UNVERIFIED"
                raise OwnerTaskRefused(row.reason) from None
            row.state = "CLAIMED"
            return OwnerTaskSession(self, row, claim, cancelled)


def _is_cancelled(callback: Callable[[], bool] | None) -> bool:
    if callback is None:
        return False
    try:
        value = callback()
        return value is not False
    except Exception:
        return True


class OwnerTaskSession:
    """Private one-attempt fixed-phase scope; no caller-supplied phase inputs."""

    def __init__(self, registry: OwnerTaskRegistry, row: _Registration, claim: OwnerTaskLease,
                 cancelled: Callable[[], bool] | None):
        self._registry, self._row, self._claim, self._cancelled = registry, row, claim, cancelled
        self._next = 0
        self._active = False
        self._evidence_ids: set[str] = set()
        self._evidence_digests: set[str] = set()

    @property
    def phase_count(self) -> int:
        return len(self._claim.binding.phases)

    def status(self) -> dict:
        with self._registry._lock:
            return {**self._registry._public(self._row), "run_id": self._claim.run_id,
                    "completed_phase_count": self._next, "active": self._active}

    def _terminal(self, state: str, reason: str) -> None:
        if self._row.state in {"CLAIMED", "RUNNING"}:
            self._row.state, self._row.reason = state, reason

    def recheck(self) -> None:
        """Before/after dispatch and before each actual local driver action."""
        with self._registry._lock:
            try:
                _require(self._row.state in {"CLAIMED", "RUNNING"}, "OWNER_TASK_STOPPED")
                _require(not _is_cancelled(self._cancelled), "OWNER_TASK_CANCELLED")
                self._registry._recheck_binding(self._claim.binding)
                _require(self._registry._lease_verify(self._claim) is True, "OWNER_TASK_DATABASE_LEASE_UNVERIFIED")
            except OwnerTaskRefused as exc:
                self._terminal("CANCELLED" if str(exc) == "OWNER_TASK_CANCELLED" else "BLOCKED", str(exc))
                raise
            except Exception:
                self._terminal("BLOCKED", "OWNER_TASK_DATABASE_LEASE_UNVERIFIED")
                raise OwnerTaskRefused("OWNER_TASK_DATABASE_LEASE_UNVERIFIED") from None

    def cancel(self) -> None:
        # Cancellation refuses future target actions/proof. An action already
        # dispatched cannot be undone; the driver must observe its recheck.
        with self._registry._lock:
            self._terminal("CANCELLED", "OWNER_TASK_CANCELLED")

    def close(self) -> None:
        with self._registry._lock:
            self._terminal("CLOSED", "OWNER_TASK_CLOSED")

    async def dispatch_next(self) -> dict:
        """Dispatch one frozen phase; return ONLY a local evidence reference.

        This is not acceptance. The independently verified browser/readback
        pipeline must resolve and rehash the returned reference. Failure,
        cancellation, stale scope or malformed result burns this session.
        """
        with self._registry._lock:
            self.recheck()
            _require(not self._active, "OWNER_TASK_PHASE_ALREADY_RUNNING")
            _require(self._next < self.phase_count, "OWNER_TASK_NO_REMAINING_PHASE")
            binding = self._claim.binding
            phase = binding.phases[self._next]
            dispatch = OwnerTaskDispatch(binding, self._claim.run_id, phase, self._next + 1, self.recheck)
            self._active = True
            self._row.state = "RUNNING"
        try:
            # Bound actual local driver time by the remaining qualification.
            self.recheck()
            remaining = (binding.expires_at - _clock(self._registry._clock)).total_seconds()
            _require(remaining > 0, "OWNER_TASK_QUALIFICATION_EXPIRED")
            reference = await asyncio.wait_for(self._registry._driver(dispatch), timeout=min(remaining, 120.0))
            self.recheck()
            _require(_ref(reference), "OWNER_TASK_PHASE_REFERENCE_INVALID")
            with self._registry._lock:
                self.recheck()
                _require(reference["evidence_id"] not in self._evidence_ids
                         and reference["evidence_digest"] not in self._evidence_digests,
                         "OWNER_TASK_PHASE_REFERENCE_REUSED")
                self._evidence_ids.add(reference["evidence_id"])
                self._evidence_digests.add(reference["evidence_digest"])
                self._next += 1
                self._row.state = "COMPLETED_REFERENCE_ONLY" if self._next == self.phase_count else "CLAIMED"
                return {
                    "registration_id": binding.registration_id, "run_id": self._claim.run_id,
                    **binding.scope.as_dict(), "phase": phase, "phase_index": dispatch.phase_index,
                    "mode": "SYNTHETIC" if binding.mode == "SYNTHETIC" else "LIVE_CANDIDATE",
                    "dispatch_status": "REFERENCE_ONLY", "evidence_ref": dict(reference),
                    "formal_owner_live": False, "independent_execution_verified": False,
                    "assertion_status": "UNVERIFIED", "model_calls": 0,
                }
        except OwnerTaskRefused as exc:
            with self._registry._lock:
                self._terminal("BLOCKED", str(exc))
            raise
        except asyncio.CancelledError:
            self.cancel()
            raise
        except Exception:
            with self._registry._lock:
                self._terminal("BLOCKED", "OWNER_TASK_DRIVER_FAILED")
            raise OwnerTaskRefused("OWNER_TASK_DRIVER_FAILED") from None
        finally:
            with self._registry._lock:
                self._active = False
