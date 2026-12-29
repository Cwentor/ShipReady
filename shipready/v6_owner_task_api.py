"""Default-off HTTP entry for the *built-in synthetic* V6 owner-task lab.

This is not the existing keyed owner lane or independent business acceptance.
The trusted embedder installs one exact synthetic driver and its corresponding
registry; the HTTP caller may only select a pre-registered case/scope/role.
No registration, target configuration, external receipt import, actual owner
execution, model call, arbitrary command, or path is accepted here.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
import re

from fastapi import APIRouter, Body, Request, Response

from .observation_contract import canonical, digest_valid
from .v2_common import data_dir, error, new_id
from .v2_projects import get_revision
from .v2_cases import get_case
from .v6_owner_driver import SyntheticOwnerTaskDriver, SCHEMA, PNG_MAGIC, MAX_PNG
from .v6_owner_registration import (
    OwnerTaskRegistry, OwnerTaskRefused, OwnerTaskSession,
    OwnerTaskScope, PUBLIC_SELECTION_FIELDS, SCOPE_FIELDS, TASK_PHASES,
)

BASE = "/api/v6/projects/{project_id}/revisions/{revision}/owner-task-runs"
SUPPORTED = frozenset(("DETAIL_RACE", "SAME_ID_DELAYED_RESPONSE"))
MAX_RUNS = 32
MAX_RUNTIME_SECONDS = 200
MODE = "SYNTHETIC_REFERENCE_ONLY"
TERMINAL = frozenset(("COMPLETED_REFERENCE_ONLY", "CANCELLED", "BLOCKED"))


def _opaque(value, prefix):
    return type(value) is str and re.fullmatch(prefix + r"_[0-9a-f]{32}", value) is not None


def _shape(payload, project_id, revision):
    if (type(payload) is not dict or set(payload) != PUBLIC_SELECTION_FIELDS
            or not _opaque(project_id, "project") or not _opaque(revision, "rev")
            or payload.get("project_id") != project_id or payload.get("revision") != revision
            or not _opaque(payload.get("registration_id"), "own6")
            or not _opaque(payload.get("case_id"), "case")
            or not _opaque(payload.get("role_ref"), "role")
            or type(payload.get("case_version")) is not int
            or not 1 <= payload["case_version"] <= 1_000_000
            or payload.get("confirm_isolated_target") is not True):
        error(422, "OWNER_TASK_SELECTION_INVALID", "请选择同项目、版本、角色及已登记的隔离合成任务。")


def _same(left, right):
    return canonical(left) == canonical(right)


def _stored_scope(scope):
    """Check actual immutable revision and approved exact case, no user hash."""
    project = get_revision(scope.project_id, scope.revision)
    case = get_case(scope.case_id, scope.case_version)
    return (project.get("project_id") == scope.project_id and project.get("revision") == scope.revision
            and case.get("project_id") == scope.project_id and case.get("case_id") == scope.case_id
            and type(case.get("case_version")) is int and case["case_version"] == scope.case_version
            and case.get("review_state") == "approved" and case.get("rule_digest") == scope.rule_digest)


@dataclass
class _Run:
    run_id: str
    scope: OwnerTaskScope
    registration_id: str
    role_ref: str
    task_kind: str
    driver: SyntheticOwnerTaskDriver
    session: OwnerTaskSession | None = None
    status: str = "QUEUED"
    reason_code: str | None = None
    cancel_requested: bool = False
    scope_revoked: bool = False
    refs: list[dict] = field(default_factory=list)
    task: asyncio.Task | None = None

    def cancelled(self):
        if self.cancel_requested or self.scope_revoked:
            return True
        try:
            if _stored_scope(self.scope) is True:
                return False
        except Exception:
            pass
        self.scope_revoked = True
        return True

    @property
    def binding(self):
        # Internal exact immutable OwnerTaskLease. Never serialized to HTTP;
        # the user cannot supply/replace a binding. No new registry bypass.
        return self.session._claim.binding


class OwnerTaskApiRuntime:
    """Trusted startup only, intentionally one concrete driver/registration.

    Each driver has a fresh exclusive DB lease and consumes one registration.
    Subsequent executions need a newly installed driver/registration. Mapping
    is copied from trusted startup; there is no public reset or install route.
    Scope and actual storage profile are checked every request. Process-local
    provenance is intentionally not restored from arbitrary stored reports.
    """
    def __init__(self, registry: OwnerTaskRegistry, drivers: dict[str, SyntheticOwnerTaskDriver],
                 *, data_directory: Path):
        if (type(registry) is not OwnerTaskRegistry or type(drivers) is not dict or len(drivers) != 1
                or not isinstance(data_directory, Path) or not data_directory.is_absolute()):
            raise TypeError("V6 owner HTTP adapter requires one trusted synthetic driver")
        rid, driver = next(iter(drivers.items()))
        # No arbitrary callable dispatcher can be reached through this HTTP
        # path. The registry must invoke *this exact actual synthetic driver*.
        if (not _opaque(rid, "own6") or type(driver) is not SyntheticOwnerTaskDriver
                or registry._driver is not driver or driver.aliases["task_kind"] not in SUPPORTED):
            raise TypeError("V6 synthetic owner registry/driver identity mismatch")
        entries = registry.list_available(driver.scope.project_id, driver.scope.revision)
        matches = [row for row in entries if row.get("registration_id") == rid]
        if (len(matches) != 1 or matches[0].get("mode") != "SYNTHETIC"
                or matches[0].get("task_kind") != driver.aliases["task_kind"]
                or matches[0].get("role_ref") != driver.aliases["role_ref"]
                or not _same({k: matches[0].get(k) for k in SCOPE_FIELDS}, driver.scope.as_dict())):
            raise TypeError("V6 synthetic owner registration not verified")
        self.registry = registry
        self._drivers = dict(drivers)
        self._data_directory = data_directory.resolve()
        self._runs: dict[str, _Run] = {}
        self._closed = False

    def _profile_check(self, request: Request):
        mode = getattr(getattr(request.app.state, "auth", None), "mode", None)
        if mode == "demo":
            error(403, "DEMO_OWNER_TASK_DISABLED", "演示实例不执行合成任务。")
        if mode != "personal":
            error(403, "OWNER_TASK_AUTH_REQUIRED", "固定合成控制器仅允许已登录的个人工作台。")
        if data_dir() != self._data_directory:
            error(409, "OWNER_TASK_PROFILE_MISMATCH", "当前工作台数据作用域未匹配固定本机控制器。")
        if self._closed:
            error(409, "OWNER_TASK_CONTROLLER_STOPPED", "本机控制器已经停止。")

    def start(self, request, project_id, revision, payload):
        self._profile_check(request)
        _shape(payload, project_id, revision)
        if len(self._runs) >= MAX_RUNS or any(row.status not in TERMINAL for row in self._runs.values()):
            error(409, "OWNER_TASK_CAPACITY", "固定合成任务正在运行或本进程记录已达上限。")
        rid = payload["registration_id"]
        driver = self._drivers.get(rid)
        if driver is None:
            error(409, "OWNER_TASK_REGISTRATION_UNAVAILABLE", "没有可执行的已登记合成任务。")
        try:
            entries = self.registry.list_available(project_id, revision)
            candidates = [row for row in entries if row.get("registration_id") == rid]
            if len(candidates) != 1:
                error(409, "OWNER_TASK_SCOPE_UNVERIFIED", "所选项目或版本没有匹配的合成任务。")
            registered = candidates[0]
            scope = OwnerTaskScope.parse({k: registered[k] for k in SCOPE_FIELDS})
        except OwnerTaskRefused:
            error(409, "OWNER_TASK_SCOPE_UNVERIFIED", "固定合成任务作用域无效。")
        if (registered.get("mode") != "SYNTHETIC" or registered.get("task_kind") not in SUPPORTED
                or registered.get("status") != "REGISTERED" or registered.get("role_ref") != payload["role_ref"]
                or not _same({k: payload[k] for k in SCOPE_FIELDS[:4]},
                             {k: scope.as_dict()[k] for k in SCOPE_FIELDS[:4]})
                or scope != driver.scope):
            error(409, "OWNER_TASK_SCOPE_UNVERIFIED", "固定任务已使用、过期或项目/角色/用例版本未匹配。")
        if not _stored_scope(scope):
            error(409, "OWNER_TASK_CASE_NOT_APPROVED", "合成任务仅允许实际存储的已批准固定用例版本。")
        row = _Run(new_id("run"), scope, rid, registered["role_ref"], registered["task_kind"], driver)
        try:
            # Server supplies plan/rule/build from actual trusted registration.
            # Caller cannot set any of these. Registry rechecks approval,
            # qualification, current identity and durable one-use lease.
            row.session = self.registry.begin(payload, server_scope=scope.as_dict(),
                                              run_id=row.run_id, cancelled=row.cancelled)
        except OwnerTaskRefused:
            error(409, "OWNER_TASK_BEGIN_BLOCKED", "本地登记的资格、作用域或一次性数据库租约未通过核验。")
        self._runs[row.run_id] = row
        row.task = asyncio.create_task(self._execute(row), name="shipready-v6-synthetic-owner")
        return self._public(row)

    def _proof(self, row, index):
        try:
            ref = row.refs[index-1]
            phase = TASK_PHASES[row.task_kind][index-1]
            document = row.driver.verify(ref, binding=row.binding, run_id=row.run_id,
                                         phase=phase, phase_index=index)
            if (not isinstance(document, dict) or document.get("schema") != SCHEMA
                    or document.get("mode") != MODE or document.get("scope") != row.scope.as_dict()
                    or document.get("run_id") != row.run_id or document.get("registration_id") != row.registration_id
                    or document.get("phase") != phase or document.get("phase_index") != index
                    or document.get("evidence_id") != ref["evidence_id"]
                    or document.get("formal_owner_live") is not False
                    or document.get("independent_execution_verified") is not False
                    or document.get("business_verdict") != "UNKNOWN"
                    or document.get("completeness") != "COMPLETE"):
                return None
            return document
        except (ValueError, OSError, TypeError, KeyError, IndexError):
            return None

    async def _phases(self, row):
        count = row.session.phase_count
        if count != len(TASK_PHASES[row.task_kind]) or not 1 <= count <= 7:
            raise ValueError("OWNER_TASK_PHASE_LIMIT")
        for index in range(1, count+1):
            if row.cancelled():
                row.session.cancel()
                return
            returned = await row.session.dispatch_next()
            if (returned.get("run_id") != row.run_id or returned.get("registration_id") != row.registration_id
                    or returned.get("phase_index") != index or returned.get("phase") != TASK_PHASES[row.task_kind][index-1]
                    or returned.get("mode") != "SYNTHETIC" or returned.get("dispatch_status") != "REFERENCE_ONLY"
                    or returned.get("formal_owner_live") is not False or returned.get("independent_execution_verified") is not False
                    or returned.get("assertion_status") != "UNVERIFIED" or returned.get("model_calls") != 0
                    or not _same({k: returned.get(k) for k in SCOPE_FIELDS},row.scope.as_dict())):
                raise ValueError("OWNER_TASK_PHASE_SCOPE_UNVERIFIED")
            ref = returned.get("evidence_ref")
            if (type(ref) is not dict or set(ref) != {"evidence_id","evidence_digest"}
                    or not _opaque(ref["evidence_id"],"v6e") or not digest_valid(ref["evidence_digest"])):
                raise ValueError("OWNER_TASK_PHASE_REFERENCE_INVALID")
            row.refs.append(dict(ref))
            if self._proof(row,index) is None:
                raise ValueError("OWNER_TASK_EVIDENCE_UNVERIFIED")
            # Yield between phases; cancellation is checked before each actual
            # driver action by the registry as well.
            await asyncio.sleep(0)

    async def _execute(self, row):
        row.status = "RUNNING"
        final_status, reason = "BLOCKED", "OWNER_TASK_PHASE_UNVERIFIED"
        try:
            await asyncio.wait_for(self._phases(row), timeout=MAX_RUNTIME_SECONDS)
            if row.scope_revoked:
                final_status, reason = "BLOCKED", "OWNER_TASK_SCOPE_CHANGED"
            elif row.cancel_requested:
                final_status, reason = "CANCELLED", "OWNER_TASK_CANCELLED"
            elif len(row.refs) == row.session.phase_count and all(self._proof(row,i) is not None for i in range(1,len(row.refs)+1)):
                final_status, reason = "COMPLETED_REFERENCE_ONLY", None
            else:
                final_status, reason = "BLOCKED", "OWNER_TASK_PHASES_INCOMPLETE"
        except asyncio.CancelledError:
            row.session.cancel()
            final_status, reason = "CANCELLED", "OWNER_TASK_CONTROLLER_SHUTDOWN"
        except asyncio.TimeoutError:
            row.session.cancel()
            final_status, reason = "BLOCKED", "OWNER_TASK_TIMEOUT"
        except Exception:
            row.session.close()
            if row.scope_revoked:
                final_status, reason = "BLOCKED", "OWNER_TASK_SCOPE_CHANGED"
            elif row.cancel_requested:
                final_status, reason = "CANCELLED", "OWNER_TASK_CANCELLED"
        finally:
            try:
                await row.driver.aclose()
            except Exception:
                final_status, reason = "BLOCKED", "OWNER_TASK_SHUTDOWN_UNVERIFIED"
            # Do not advertise terminal state while the synthetic server is
            # still being shut down. Late cancellation adds no retroactive
            # claim about already completed observations.
            row.status, row.reason_code = final_status, reason

    def _record(self, request, project_id, revision, run_id):
        self._profile_check(request)
        if not _opaque(project_id,"project") or not _opaque(revision,"rev") or not _opaque(run_id,"run"):
            error(404,"OWNER_TASK_RUN_NOT_FOUND","该作用域无本进程固定合成任务记录。")
        row = self._runs.get(run_id)
        if row is None or row.scope.project_id != project_id or row.scope.revision != revision:
            error(404,"OWNER_TASK_RUN_NOT_FOUND","该作用域无本进程固定合成任务记录。")
        return row

    def _public(self, row):
        phases = []
        for i, ref in enumerate(row.refs, 1):
            doc = self._proof(row,i)
            phase = TASK_PHASES[row.task_kind][i-1]
            result = {"phase":phase, "phase_index":i, **ref,
                      "evidence_status":"REHASHED_SYNTHETIC_RECEIPT" if doc else "UNVERIFIED_EVIDENCE",
                      "business_verdict":"UNKNOWN"}
            if doc is not None:
                # Doc is rehashed, same-scope, append-only and produced by the
                # exact concrete synthetic driver. Only finite observation
                # fields leave this API; no root paths or binding aliases.
                keys = ("actual_dom","expected_fixture_dom","independent_readback","fixture_comparison",
                        "timeline","request_order","response_fulfillment_order","console_counts","completeness","limitations")
                result.update({k:doc[k] for k in keys})
                result["screenshot"] = {**doc["screenshot"],
                    "url":f"/api/v6/projects/{row.scope.project_id}/revisions/{row.scope.revision}/owner-task-runs/{row.run_id}/evidence/{ref['evidence_id']}/image"}
            phases.append(result)
        integrity = ("UNVERIFIED_EVIDENCE" if any(p["evidence_status"]=="UNVERIFIED_EVIDENCE" for p in phases)
                     else ("VERIFIED_SYNTHETIC_REFERENCES" if phases else "NOT_CAPTURED"))
        status = ("CANCELLING" if row.cancel_requested and row.status not in TERMINAL else row.status)
        # A tampered historical receipt does not rewrite actual recorded run
        # lifecycle; the visible combined integrity is explicitly unverified.
        return {"run_id":row.run_id, "project_id":row.scope.project_id, "revision":row.scope.revision,
                "case_id":row.scope.case_id, "case_version":row.scope.case_version,
                "registration_id":row.registration_id, "role_ref":row.role_ref, "task_kind":row.task_kind,
                "status":status, "reason_code":row.reason_code, "mode":MODE,
                "operation_kind":"ACTUAL_BROWSER_SYNTHETIC_SELF_TEST",
                "actual_browser_synthetic_observations_captured":any(p["evidence_status"]=="REHASHED_SYNTHETIC_RECEIPT" for p in phases),
                "formal_owner_live":False,"independent_execution_verified":False,
                "business_verdict":"UNKNOWN","model_calls":0,
                "phase_count":len(TASK_PHASES[row.task_kind]),"captured_phase_count":len(row.refs),
                "verified_phase_count":sum(p["evidence_status"]=="REHASHED_SYNTHETIC_RECEIPT" for p in phases),
                "integrity_status":integrity,"phases":phases,
                "historical_recovery":"UNAVAILABLE_AFTER_PROCESS_RESTART"}

    def get(self,request,project_id,revision,run_id):
        return self._public(self._record(request,project_id,revision,run_id))

    def list(self,request,project_id,revision):
        self._profile_check(request)
        get_revision(project_id,revision)
        return {"project_id":project_id,"revision":revision,"mode":MODE,
                "runs":[self._public(r) for r in self._runs.values()
                        if (r.scope.project_id,r.scope.revision)==(project_id,revision)],
                "historical_recovery":"UNAVAILABLE_AFTER_PROCESS_RESTART"}

    def cancel(self,request,project_id,revision,run_id,payload):
        if type(payload) is not dict or payload:
            error(422,"OWNER_TASK_CANCEL_INVALID","取消不接受目标指令或参数。")
        row = self._record(request,project_id,revision,run_id)
        if row.status not in TERMINAL:
            row.cancel_requested = True
            row.session.cancel()
        return self._public(row)

    def image(self,request,project_id,revision,run_id,evidence_id):
        row = self._record(request,project_id,revision,run_id)
        if not _opaque(evidence_id,"v6e"):
            error(404,"OWNER_TASK_EVIDENCE_NOT_FOUND","该作用域无已核验合成截图。")
        for index,ref in enumerate(row.refs,1):
            if ref["evidence_id"] != evidence_id:
                continue
            doc = self._proof(row,index)
            if doc is None:
                break
            image = row.driver.image_bytes(ref,binding=row.binding,run_id=row.run_id,
                                           phase=TASK_PHASES[row.task_kind][index-1],phase_index=index)
            if (type(image) is bytes and len(image)<=MAX_PNG and image.startswith(PNG_MAGIC)
                    and len(image)==doc["screenshot"]["bytes"]
                    and sha256(image).hexdigest()==doc["screenshot"]["sha256"]):
                return Response(image,media_type="image/png",headers={"Cache-Control":"no-store",
                    "X-Evidence-SHA256":doc["screenshot"]["sha256"],"X-Content-Type-Options":"nosniff"})
            break
        error(404,"OWNER_TASK_EVIDENCE_NOT_FOUND","该作用域无已核验合成截图。")

    async def shutdown(self):
        if self._closed:
            return
        self._closed = True
        tasks=[]
        for row in self._runs.values():
            if row.status not in TERMINAL:
                row.cancel_requested=True
                row.session.cancel()
                if row.task and not row.task.done():
                    tasks.append(row.task)
        if tasks:
            # Allow cooperative recheck/cleanup to complete, then stop only
            # these task(s). No external processes are affected.
            _, pending=await asyncio.wait(tasks,timeout=8)
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending,return_exceptions=True)
        for driver in self._drivers.values():
            await driver.aclose()


def create_router(runtime: OwnerTaskApiRuntime | None = None):
    if runtime is not None and type(runtime) is not OwnerTaskApiRuntime:
        raise TypeError("V6 owner tasks require trusted local runtime")
    router = APIRouter()

    def installed(request, *, writing=False):
        if request.query_params:
            error(422,"OWNER_TASK_QUERY_INVALID","固定合成任务不接受额外查询参数。")
        if getattr(getattr(request.app.state,"auth",None),"mode",None)=="demo" and writing:
            error(403,"DEMO_OWNER_TASK_DISABLED","演示实例不执行合成任务。")
        if runtime is None:
            error(409,"OWNER_TASK_CONTROLLER_UNAVAILABLE","未安装实际本机合成控制器；本轮受阻。")
        return runtime

    @router.post(BASE,status_code=202)
    async def start(project_id:str,revision:str,request:Request,payload:dict=Body(...)):
        # Never parse/echo unknown values in an error.
        _shape(payload,project_id,revision)
        return installed(request,writing=True).start(request,project_id,revision,payload)

    @router.get(BASE)
    async def list_runs(project_id:str,revision:str,request:Request):
        return installed(request).list(request,project_id,revision)

    @router.get(BASE+"/{run_id}")
    async def get_run(project_id:str,revision:str,run_id:str,request:Request):
        return installed(request).get(request,project_id,revision,run_id)

    @router.post(BASE+"/{run_id}/cancel")
    async def cancel(project_id:str,revision:str,run_id:str,request:Request,payload:dict=Body(default={})):
        return installed(request,writing=True).cancel(request,project_id,revision,run_id,payload)

    @router.get(BASE+"/{run_id}/evidence/{evidence_id}/image")
    async def image(project_id:str,revision:str,run_id:str,evidence_id:str,request:Request):
        return installed(request).image(request,project_id,revision,run_id,evidence_id)

    return router
