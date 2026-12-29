"""Synthetic protocol tests; no qualified owner environment or model is used."""
from __future__ import annotations

import asyncio
from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from uuid import uuid4

import pytest

from shipready import v6_owner_registration as owner
from shipready.observation_contract import canonical
from shipready.owner_target import SealedOwnerDocument


def oid(prefix):
    return prefix + "_" + uuid4().hex


def digest(value):
    return sha256(value.encode()).hexdigest()


class Drill:
    """Independent in-process test authority only: explicitly SYNTHETIC."""
    def __init__(self, mode="SYNTHETIC", check_result="CONTRACT_DRILL_ONLY",
                 task_kind="DETAIL_RACE"):
        self.now = datetime(2030, 1, 1, tzinfo=timezone.utc)
        self.scope = {"project_id": oid("project"), "revision": oid("rev"),
                      "case_id": oid("case"), "case_version": 1,
                      "plan_digest": digest("plan"), "rule_digest": digest("rule"),
                      "target_build": digest("built-copy")}
        self.approval_ref = oid("approval")
        qualification_ref = oid("qual")
        self.common = {"target_ref": oid("target"), "role_ref": oid("role"),
                       "environment_ref": oid("env"), "database_ref": oid("db"),
                       "runner_digest": digest("frozen-local-controller"), "task_kind": task_kind}
        self.approvals = {}
        self.qualifications = {}
        self.claims = {}
        self.actual_dispatches = []
        self.claim_count = 0
        self.current_change = None
        self.lease_revoked = False
        self.cancel = False
        self.failure = None
        self.response = None
        approval = {"schema": owner.APPROVAL_SCHEMA, "approval_ref": self.approval_ref,
                    "scope": self.scope, **self.common, "qualification_ref": qualification_ref,
                    "mode": mode, "not_before": self.iso(-1), "expires_at": self.iso(30)}
        self.approval_hash = self.seal(self.approvals, self.approval_ref, "v6_owner_task_approval", approval)
        checks = {}
        for name in sorted(owner.QUALIFICATION_CHECKS):
            ref = oid("evi")
            check = {"schema": owner.CHECK_SCHEMA, "qualification_ref": qualification_ref,
                     "approval_digest": self.approval_hash, "target_build": self.scope["target_build"],
                     **{k: self.common[k] for k in ("target_ref", "role_ref", "environment_ref",
                                                    "database_ref", "runner_digest")},
                     "mode": mode, "check": name, "result": check_result, "captured_at": self.iso(-0.2)}
            checks[name] = {"evidence_id": ref, "evidence_digest": self.seal(
                self.qualifications, ref, "v6_owner_task_isolation_check", check)}
        qual = {"schema": owner.QUALIFICATION_SCHEMA, "qualification_ref": qualification_ref,
                "approval_ref": self.approval_ref, "approval_digest": self.approval_hash,
                "scope": self.scope, **self.common, "mode": mode, "captured_at": self.iso(0),
                "expires_at": self.iso(10), "checks": checks}
        self.qual_ref = qualification_ref
        self.qual_hash = self.seal(self.qualifications, qualification_ref, "v6_owner_task_qualification", qual)
        self.registry = self.make_registry()

    def iso(self, minutes):
        return (self.now + timedelta(minutes=minutes)).isoformat()

    @staticmethod
    def seal(destination, ref, kind, obj):
        raw = canonical(obj)
        checksum = sha256(raw).hexdigest()
        destination[ref] = SealedOwnerDocument(ref, kind, checksum, raw)
        return checksum

    def current(self, binding):
        # A fixture-only identity echo. In LIVE the startup adapter MUST
        # independently recompute current scope, role, build and isolation.
        current = binding.expected_current_identity()
        if self.current_change:
            current.update(self.current_change)
        return current

    def claim(self, lease):
        self.claim_count += 1
        if lease.database_ref in self.claims:
            return False
        self.claims[lease.database_ref] = lease
        return True

    def verify(self, lease):
        return not self.lease_revoked and self.claims.get(lease.database_ref) == lease

    async def driver(self, dispatch):
        dispatch.recheck()
        self.actual_dispatches.append(dispatch)
        if self.failure:
            raise RuntimeError(self.failure)
        if self.response is not None:
            return self.response
        return {"evidence_id": oid("evi"), "evidence_digest": digest(dispatch.phase + dispatch.run_id)}

    def make_registry(self, driver=None):
        return owner.OwnerTaskRegistry(
            approval_reader=self.approvals.get, qualification_reader=self.qualifications.get,
            scope_reader=self.current, lease_claim=self.claim, lease_verify=self.verify,
            driver=driver or self.driver, clock=lambda: self.now,
        )

    def register(self):
        return self.registry.register(self.approval_ref, self.approval_hash)

    def payload(self, registration):
        return {"registration_id": registration["registration_id"],
                **{k: self.scope[k] for k in owner.SCOPE_FIELDS[:4]},
                "role_ref": self.common["role_ref"], "confirm_isolated_target": True}

    def begin(self, registration=None, **kwargs):
        registration = registration or self.register()
        return self.registry.begin(self.payload(registration), server_scope=self.scope,
                                   run_id=oid("run"), **kwargs)


def refused(fn, code):
    with pytest.raises(owner.OwnerTaskRefused) as exc:
        fn()
    assert str(exc.value) == code


def test_default_no_registry_and_no_caller_qualification():
    registry = owner.OwnerTaskRegistry()
    assert registry.get_status()["status"] == "BLOCKED"
    assert registry.get_status()["formal_owner_live"] is False
    drill = Drill()
    local = drill.register()
    refused(lambda: registry.begin(drill.payload(local), server_scope=drill.scope,
                                   run_id=oid("run")), "OWNER_TASK_CONTROLLER_UNAVAILABLE")
    refused(lambda: registry.register(drill.approval_ref, drill.approval_hash),
            "OWNER_TASK_CONTROLLER_UNAVAILABLE")
    assert registry.list_available(drill.scope["project_id"], drill.scope["revision"]) == []


@pytest.mark.parametrize("field", ["path", "program", "command", "password", "username",
                                   "credentials", "url", "body", "selector", "report", "mode",
                                   "plan_digest", "target_build", "qualification", "lease", "evidence_ref"])
def test_public_selection_refuses_every_extra_field(field):
    drill = Drill()
    reg = drill.register()
    payload = {**drill.payload(reg), field: "UNTRUSTED_CALLER_MATERIAL"}
    refused(lambda: drill.registry.begin(payload, server_scope=drill.scope, run_id=oid("run")),
            "OWNER_TASK_REQUEST_INVALID")
    assert drill.claim_count == 0 and not drill.actual_dispatches


@pytest.mark.parametrize("field", ["plan_digest", "rule_digest", "target_build", "revision", "case_version"])
def test_scope_and_case_version_bound_to_server_registration(field):
    drill = Drill()
    reg = drill.register()
    replacement = 2 if field == "case_version" else oid("rev") if field == "revision" else digest("other")
    swapped = {**drill.scope, field: replacement}
    refused(lambda: drill.registry.begin(drill.payload(reg), server_scope=swapped, run_id=oid("run")),
            "OWNER_TASK_SCOPE_MISMATCH")
    assert drill.claim_count == 0


def test_wrong_role_wrong_case_and_strict_confirmation():
    drill = Drill()
    reg = drill.register()
    for field, value, error in (("role_ref", oid("role"), "OWNER_TASK_SCOPE_MISMATCH"),
                                ("case_id", oid("case"), "OWNER_TASK_SCOPE_MISMATCH"),
                                ("confirm_isolated_target", 1, "OWNER_TASK_REQUEST_INVALID"),
                                ("case_version", True, "OWNER_TASK_SCOPE_MISMATCH")):
        refused(lambda: drill.registry.begin({**drill.payload(reg), field: value},
                                             server_scope=drill.scope, run_id=oid("run")), error)
    assert drill.claim_count == 0


def test_synthetic_fixed_order_and_one_attempt_no_verified_live():
    drill = Drill()
    reg = drill.register()
    assert drill.register() == reg  # same prior registration, never new lease
    assert reg["mode"] == "SYNTHETIC" and not reg["formal_owner_live"]
    for private in ("target_ref", "environment_ref", "database_ref", "runner_digest", "approval_ref"):
        assert private not in reg
    assert drill.registry.list_available(drill.scope["project_id"], drill.scope["revision"]) == [reg]
    assert drill.registry.list_available(oid("project"), drill.scope["revision"]) == []
    session = drill.begin(reg)
    assert drill.claim_count == 1

    async def go():
        results = [await session.dispatch_next() for _ in range(session.phase_count)]
        assert [r["phase"] for r in results] == list(owner.TASK_PHASES["DETAIL_RACE"])
        assert all(r["mode"] == "SYNTHETIC" and r["dispatch_status"] == "REFERENCE_ONLY"
                   and r["assertion_status"] == "UNVERIFIED"
                   and r["formal_owner_live"] is False
                   and r["independent_execution_verified"] is False for r in results)
        with pytest.raises(owner.OwnerTaskRefused, match="OWNER_TASK_STOPPED"):
            await session.dispatch_next()

    asyncio.run(go())
    assert session.status()["status"] == "COMPLETED_REFERENCE_ONLY"
    assert [r.phase for r in drill.actual_dispatches] == list(owner.TASK_PHASES["DETAIL_RACE"])
    with pytest.raises(FrozenInstanceError):
        drill.actual_dispatches[0].phase = "arbitrary"
    refused(lambda: drill.begin(reg), "OWNER_TASK_ALREADY_USED")
    assert drill.claim_count == 1


def test_local_durable_lease_authority_blocks_reuse_after_new_registry():
    drill = Drill(task_kind="SAME_ID_DELAYED_RESPONSE")
    first = drill.begin()
    first.close()
    drill.registry = drill.make_registry()  # process-local registration reset; separate authority stays
    new = drill.register()
    refused(lambda: drill.begin(new), "OWNER_TASK_DATABASE_LEASE_UNVERIFIED")
    assert drill.claim_count == 2
    refused(lambda: drill.begin(new), "OWNER_TASK_ALREADY_USED")
    assert not drill.actual_dispatches


def test_live_mode_enum_cannot_upgrade_drill():
    drill = Drill(mode="LIVE", check_result="CONTRACT_DRILL_ONLY")
    refused(drill.register, "OWNER_TASK_ISOLATION_CHECK_UNVERIFIED")
    assert drill.registry.get_status()["status"] == "BLOCKED"
    assert not drill.actual_dispatches and drill.claim_count == 0


def test_tampered_missing_and_expired_attestation_are_rejected():
    drill = Drill()
    ref = next(key for key in drill.qualifications if key != drill.qual_ref)
    original = drill.qualifications[ref]
    drill.qualifications[ref] = SealedOwnerDocument(ref, original.kind, original.sha256, original.raw + b" ")
    refused(drill.register, "OWNER_TASK_TRUSTED_EVIDENCE_UNVERIFIED")
    drill.qualifications[ref] = original
    reg = drill.register()
    drill.now += timedelta(minutes=11)
    assert drill.registry.list_available(drill.scope["project_id"], drill.scope["revision"])[0]["status"] == "EXPIRED"
    refused(lambda: drill.begin(reg), "OWNER_TASK_QUALIFICATION_EXPIRED")
    assert drill.claim_count == 0


def test_case_revocation_and_database_lease_rechecked_before_dispatch():
    drill = Drill()
    reg = drill.register()
    drill.current_change = {"case_approved": False}
    refused(lambda: drill.begin(reg), "OWNER_TASK_CURRENT_SCOPE_CHANGED")
    assert drill.claim_count == 0
    drill.current_change = None
    session = drill.begin(reg)
    drill.lease_revoked = True
    with pytest.raises(owner.OwnerTaskRefused, match="OWNER_TASK_DATABASE_LEASE_UNVERIFIED"):
        asyncio.run(session.dispatch_next())
    assert not drill.actual_dispatches and session.status()["status"] == "BLOCKED"


def test_expiry_and_stale_build_cancel_before_action():
    drill = Drill()
    session = drill.begin()
    changed_scope = {**drill.scope, "target_build": digest("different served build")}
    drill.current_change = {"scope": changed_scope}
    with pytest.raises(owner.OwnerTaskRefused, match="OWNER_TASK_CURRENT_SCOPE_CHANGED"):
        asyncio.run(session.dispatch_next())
    assert not drill.actual_dispatches
    second = Drill()
    session = second.begin()
    second.now += timedelta(minutes=11)
    with pytest.raises(owner.OwnerTaskRefused, match="OWNER_TASK_QUALIFICATION_EXPIRED"):
        asyncio.run(session.dispatch_next())
    assert not second.actual_dispatches


def test_cancelled_before_and_during_actual_local_driver_no_further_action():
    drill = Drill()
    reg = drill.register()
    refused(lambda: drill.begin(reg, cancelled=lambda: True), "OWNER_TASK_CANCELLED")
    assert drill.claim_count == 0

    async def go():
        ready, resume = asyncio.Event(), asyncio.Event()
        async def driver(ctx):
            ctx.recheck()
            ready.set()
            await resume.wait()
            ctx.recheck()  # required immediately before subsequent action
            drill.actual_dispatches.append(ctx)
            return {"evidence_id": oid("evi"), "evidence_digest": digest("not-reachable")}
        drill.registry = drill.make_registry(driver)
        reg2 = drill.register()
        session = drill.begin(reg2, cancelled=lambda: drill.cancel)
        active = asyncio.create_task(session.dispatch_next())
        await ready.wait()
        drill.cancel = True
        session.cancel()
        resume.set()
        with pytest.raises(owner.OwnerTaskRefused):
            await active
        assert session.status()["status"] == "CANCELLED"
        with pytest.raises(owner.OwnerTaskRefused):
            await session.dispatch_next()

    asyncio.run(go())
    assert not drill.actual_dispatches


def test_concurrent_phase_cannot_double_dispatch():
    drill = Drill()

    async def go():
        entered, proceed = asyncio.Event(), asyncio.Event()
        async def driver(ctx):
            ctx.recheck()
            drill.actual_dispatches.append(ctx)
            entered.set()
            await proceed.wait()
            ctx.recheck()
            return {"evidence_id": oid("evi"), "evidence_digest": digest(ctx.phase)}
        drill.registry = drill.make_registry(driver)
        session = drill.begin()
        first = asyncio.create_task(session.dispatch_next())
        await entered.wait()
        with pytest.raises(owner.OwnerTaskRefused, match="OWNER_TASK_PHASE_ALREADY_RUNNING"):
            await session.dispatch_next()
        proceed.set()
        result = await first
        assert result["phase"] == "CTRL_DISTINCT"

    asyncio.run(go())
    assert len(drill.actual_dispatches) == 1


def test_receipt_verdict_and_reused_evidence_are_refused_without_pass():
    drill = Drill()
    drill.response = {"evidence_id": oid("evi"), "evidence_digest": digest("proof"),
                      "formal_owner_live": True, "verdict": "PASS"}
    session = drill.begin()
    with pytest.raises(owner.OwnerTaskRefused, match="OWNER_TASK_PHASE_REFERENCE_INVALID"):
        asyncio.run(session.dispatch_next())
    assert session.status()["status"] == "BLOCKED"
    drill2 = Drill()
    drill2.response = {"evidence_id": oid("evi"), "evidence_digest": digest("same-reference")}
    session2 = drill2.begin()
    asyncio.run(session2.dispatch_next())
    with pytest.raises(owner.OwnerTaskRefused, match="OWNER_TASK_PHASE_REFERENCE_REUSED"):
        asyncio.run(session2.dispatch_next())
    assert session2.status()["status"] == "BLOCKED"


def test_untrusted_driver_exception_never_leaks_raw_error():
    drill = Drill()
    drill.failure = "example-token-that-must-not-leak"
    session = drill.begin()
    with pytest.raises(owner.OwnerTaskRefused, match="^OWNER_TASK_DRIVER_FAILED$"):
        asyncio.run(session.dispatch_next())
    assert session.status()["reason_code"] == "OWNER_TASK_DRIVER_FAILED"
    assert "example-token" not in str(session.status())


def test_actual_platform_side_lease_ledger_persists_consumed_alias(tmp_path, monkeypatch):
    # Real SQLite product-side ledger in an isolated test directory. No
    # target database, VM or owner app is opened or modified by this test.
    monkeypatch.setenv("SHIPREADY_DATA_DIR", str(tmp_path / "platform-store"))
    drill = Drill(task_kind="SAME_ID_DELAYED_RESPONSE")
    ledger = owner.OwnerTaskLeaseLedger()
    def runtime(local_ledger):
        return owner.OwnerTaskRegistry(approval_reader=drill.approvals.get,
            qualification_reader=drill.qualifications.get, scope_reader=drill.current,
            lease_claim=local_ledger.claim, lease_verify=local_ledger.verify,
            driver=drill.driver, clock=lambda: drill.now)
    drill.registry = runtime(ledger)
    session = drill.begin()
    session.recheck()
    session.close()
    # Fresh registry and ledger instances simulate a service restart but
    # use the same durable platform store, never the target's database.
    drill.registry = runtime(owner.OwnerTaskLeaseLedger())
    reg = drill.register()
    refused(lambda: drill.begin(reg), "OWNER_TASK_DATABASE_LEASE_UNVERIFIED")
    assert not drill.actual_dispatches
    # Only one persistent consumed alias, no local credential/content fields.
    import sqlite3
    with sqlite3.connect(tmp_path / "platform-store" / "upgrade.sqlite3") as db:
        cols = [row[1] for row in db.execute("PRAGMA table_info(v6_owner_task_leases)")]
        assert cols == ["database_ref", "run_id", "claim_digest"]
        assert db.execute("SELECT COUNT(*) FROM v6_owner_task_leases").fetchone()[0] == 1
