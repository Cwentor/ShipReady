"""Explicit project-scoped model routing, never an authorization or a call.

Project preferences store only channel, network policy and monotonic version.
No endpoints, usernames, passwords, keys, account or provider secret fields.
The old explicit-v2 path remains compatible until a profile is first saved.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
import sqlite3
import os
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .v2_common import data_dir, error, utc_now

router=APIRouter()
SCHEMA="shipready.model-profile/v1"
NOTICE="项目模型通道未授权此派发；仅保留离线结果，不切换到其他模型。"
CHANGED="项目模型通道已改变，原任务未继续派发或保存迟到结果。"
API_LABEL="Configured API model"
_CHANNELS={"OFFLINE","LOCAL_QWEN","API","SOL"}
_NETWORKS={"LOCAL_ONLY","EXTERNAL_EXPLICIT"}


class ProfileInput(BaseModel):
    model_config=ConfigDict(strict=True,extra="forbid")
    channel:Literal["OFFLINE","LOCAL_QWEN","API","SOL"]
    network_policy:Literal["LOCAL_ONLY","EXTERNAL_EXPLICIT"]="LOCAL_ONLY"
    expected_version:int=Field(ge=0,le=2_000_000_000)

    @model_validator(mode="after")
    def _compatible(self):
        if ((self.channel in {"OFFLINE","LOCAL_QWEN"} and self.network_policy!="LOCAL_ONLY")
                or (self.channel=="SOL" and self.network_policy!="EXTERNAL_EXPLICIT")):
            raise ValueError("模型通道与网络策略不匹配；云端必须显式选择允许外部处理。")
        return self


@dataclass(frozen=True)
class Profile:
    channel:str="OFFLINE"
    network_policy:str="LOCAL_ONLY"
    version:int=0
    updated_at:str|None=None
    available:bool=True

    @property
    def legacy(self):
        return self.available and self.version==0

    @property
    def binding(self):
        return {"channel":self.channel,"network_policy":self.network_policy,
                "profile_version":self.version,"legacy_compatibility":self.legacy,
                "available":self.available}

    def permits(self, provider):
        if not self.available:return False
        if self.legacy:return provider in ("local","sol","sol_agent")
        if self.channel=="LOCAL_QWEN":return provider=="local" and self.network_policy=="LOCAL_ONLY"
        if self.channel=="SOL":return provider in ("sol","sol_agent") and self.network_policy=="EXTERNAL_EXPLICIT"
        if self.channel=="API" and provider=="api":
            # Treat any non-literal-loopback endpoint as potentially external.
            # Config validation here uses presence-only credentials, never reads
            # actual key material or connects.
            if self.network_policy=="EXTERNAL_EXPLICIT":return True
            from .local_analysis import APISettings
            from .model_gateway import GatewayError
            try:return APISettings.configured(public_only=True).local_only
            except GatewayError:return False
        return False


def _table(db,name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(name,)).fetchone() is not None


def _read(db,project_id):
    if not _table(db,"v6_model_profiles"):return Profile()
    row=db.execute("SELECT channel,network_policy,profile_version,updated_at FROM v6_model_profiles WHERE project_id=?",(project_id,)).fetchone()
    if row is None:return Profile()
    channel,network,version,updated=row
    if (channel not in _CHANNELS or network not in _NETWORKS or type(version) is not int or version<1 or
            not isinstance(updated,str) or (channel in {"OFFLINE","LOCAL_QWEN"} and network!="LOCAL_ONLY")
            or (channel=="SOL" and network!="EXTERNAL_EXPLICIT")):
        return Profile(available=False)
    return Profile(channel,network,version,updated)


def policy_for_project(project_id,db=None):
    try:
        if db is not None:return _read(db,project_id)
        path=data_dir()/"upgrade.sqlite3"
        if path.is_symlink():return Profile(available=False)
        if not path.exists():return Profile()
        if not path.is_file():return Profile(available=False)
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.5)) as local:
            local.execute("PRAGMA query_only=ON")
            return _read(local,project_id)
    except (sqlite3.Error,OSError,ValueError):return Profile(available=False)


def matches(project_id,provider,binding,db=None):
    profile=policy_for_project(project_id,db)
    return profile.binding==binding and profile.permits(provider)


def ensure_schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS v6_model_profiles(
        project_id TEXT PRIMARY KEY, channel TEXT NOT NULL,
        network_policy TEXT NOT NULL, profile_version INTEGER NOT NULL, updated_at TEXT NOT NULL)""")



def record_opinion(db,row,opinion):
    """Keep validated, restored model advisory content separately from
    program-generated facts or human review. Never store raw prompt/HTTP data.
    A successful job writes this once in the same transaction as completion."""
    from .local_analysis import canonical,digest
    db.execute("""CREATE TABLE IF NOT EXISTS v6_validated_model_opinions(
        job_id TEXT PRIMARY KEY,project_id TEXT NOT NULL,revision TEXT NOT NULL,
        run_id TEXT,case_id TEXT,task TEXT NOT NULL,opinion_digest TEXT NOT NULL,
        opinion_json TEXT NOT NULL,recorded_at TEXT NOT NULL)""")
    db.execute("INSERT INTO v6_validated_model_opinions VALUES(?,?,?,?,?,?,?,?,?)",
               (row["job_id"],row["project_id"],row["revision"],row["run_id"],row["case_id"],row["task"],
                digest(opinion),canonical(opinion),utc_now()))


def original_opinion(db,row):
    """Read only exact immutable accepted advisory opinion, not a fact."""
    from .local_analysis import digest
    import json
    if db is None or row.get("status")!="complete" or not _table(db,"v6_validated_model_opinions"):return None
    saved=db.execute("SELECT * FROM v6_validated_model_opinions WHERE job_id=?",(row["job_id"],)).fetchone()
    if not saved:return None
    if any(saved[k]!=row.get(k) for k in ("job_id","project_id","revision","run_id","case_id","task")):return None
    try:
        content=json.loads(saved["opinion_json"])
        if digest(content)!=saved["opinion_digest"]:return None
    except (ValueError,TypeError,RecursionError):return None
    return {"schema":"shipready.validated-model-opinion/v1","advisory_only":True,"observed_fact":False,
            "digest":saved["opinion_digest"],"content":content,"recorded_at":saved["recorded_at"],
            "raw_provider_response_stored":False}

def _authorization(project_id,profile):
    from . import model_document_policy
    authorized=False;updated=None
    path=data_dir()/"upgrade.sqlite3"
    try:
        if path.is_file() and not path.is_symlink():
            with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.5)) as db:
                if _table(db,"v2_analysis_auth"):
                    row=db.execute("SELECT authorized,updated_at FROM v2_analysis_auth WHERE project_id=?",(project_id,)).fetchone()
                    if row:authorized=row[0]==1;updated=row[1]
    except (sqlite3.Error,OSError,ValueError):
        authorized=False;updated=None
    return {"project_authorized":authorized,"updated_at":updated,"requires_exact_preview":True,
            "requires_per_dispatch_consent_external":True,
            "document_local_only":model_document_policy.blocked(project_id),
            "profile_selection_is_authorization":False,
            "external_permitted_by_policy":profile.available and not profile.legacy and profile.network_policy=="EXTERNAL_EXPLICIT"}


_SOL_STARTUP_STATES={"CHATGPT_SIGNED_IN","NOT_SIGNED_IN","UNAVAILABLE","EXPLICIT_DISABLED",
                     "EXPLICIT_CONFIGURED","EXPLICIT_OTHER_MODE","DEFERRED_EXPLICIT_ENV"}


def _recommendation(profile,auth,modes):
    """Display a preference, not an authorization, login, or model call.

    Explicit saved selection always wins. For a never-saved project retain
    explicit environment intent instead of silently overriding Qwen/API/offline.
    The native launcher reports a bounded status observation, not credentials
    and not proof of an actual model connection.
    """
    startup=os.getenv("SHIPREADY_SOL_DISCOVERY_STATE","")
    if startup not in _SOL_STARTUP_STATES:startup="NOT_CHECKED"
    configured={row["mode"] for row in modes if row["state"] in {"CONFIGURED_UNVERIFIED","AVAILABLE"}}
    if not profile.available or auth["document_local_only"]:
        return "OFFLINE","LOCAL_ONLY",startup,"DOCUMENT_OR_POLICY_LOCAL_ONLY"
    if not profile.legacy:
        return profile.channel,profile.network_policy,startup,"SAVED_EXPLICIT_PROFILE"
    intent=os.getenv("SHIPREADY_MODEL_MODE","").lower()
    if intent in {"off","offline"}:return "OFFLINE","LOCAL_ONLY",startup,"EXPLICIT_OFFLINE"
    if intent in {"local","qwen"}:return "LOCAL_QWEN","LOCAL_ONLY",startup,"EXPLICIT_LOCAL"
    if intent=="api":return "API","LOCAL_ONLY",startup,"EXPLICIT_API"
    if intent=="sol":
        return ("SOL","EXTERNAL_EXPLICIT",startup,"EXPLICIT_SOL") if "CODEX_CLI" in configured else ("OFFLINE","LOCAL_ONLY",startup,"SOL_UNAVAILABLE")
    qwen=os.getenv("SHIPREADY_QWEN_ENABLED")=="1"
    api=os.getenv("SHIPREADY_API_ENABLED")=="1"
    legacy=os.getenv("SHIPREADY_LIVE_ENABLED")=="1"
    if qwen and api:return "OFFLINE","LOCAL_ONLY",startup,"EXPLICIT_CHANNEL_CHOICE_REQUIRED"
    if qwen:return "LOCAL_QWEN","LOCAL_ONLY",startup,"EXPLICIT_LOCAL"
    if api:return "API","LOCAL_ONLY",startup,"EXPLICIT_API"
    if legacy:
        if "LOCAL_QWEN" in configured and "API" not in configured:return "LOCAL_QWEN","LOCAL_ONLY",startup,"EXPLICIT_LOCAL"
        if "API" in configured and "LOCAL_QWEN" not in configured:return "API","LOCAL_ONLY",startup,"EXPLICIT_API"
        return "OFFLINE","LOCAL_ONLY",startup,"EXPLICIT_CHANNEL_CHOICE_REQUIRED"
    if "CODEX_CLI" in configured:
        return "SOL","EXTERNAL_EXPLICIT",startup,"SOL_DEFAULT_RECOMMENDATION"
    return "OFFLINE","LOCAL_ONLY",startup,"SOL_UNAVAILABLE"


def _public(project_id):
    from .v2_model_status import status_payload
    profile=policy_for_project(project_id)
    auth=_authorization(project_id,profile)
    state=status_payload(project_id,include_api=True)
    channel={"LOCAL_QWEN":"LOCAL_QWEN","CODEX_CLI":"SOL","SOL_AGENT":"SOL","API":"API","OFFLINE":"OFFLINE"}
    mapping={"LOCAL_QWEN":"local","CODEX_CLI":"sol","SOL_AGENT":"sol_agent","API":"api"}
    modes=state["modes"]
    for mode in modes:
        name=mode["mode"];owner=channel[name]
        permitted=owner=="OFFLINE" or (profile.permits(mapping[name]) and not auth["document_local_only"])
        stats=mode["statistics"]
        if not state["statistics_available"]:activity="UNKNOWN"
        elif stats["recorded_validation_successes"]:activity="VALIDATED_RESPONSE_RECORDED"
        elif stats["worker_submissions_received"]:activity="OPERATOR_SUBMISSION_RECORDED"
        elif stats["platform_attempts_recorded"]:activity="REQUEST_ATTEMPT_RECORDED"
        else:activity="NO_ATTEMPT_RECORDED"
        mode.update(channel=owner,selected=profile.channel==owner,policy_permitted=permitted,
                    policy_reason_code=("DOCUMENT_LOCAL_ONLY" if owner!="OFFLINE" and auth["document_local_only"] else
                                        "POLICY_BLOCKED" if not permitted else "LEGACY_EXPLICIT_ONLY" if profile.legacy and owner!="OFFLINE" else "ALLOWED_SELECTION"),
                    probe_status="NOT_PERFORMED",activity_state=activity)
    recommendation,network,startup,recommendation_reason=_recommendation(profile,auth,modes)
    return {"schema":SCHEMA,"project_id":project_id,"channel":profile.channel,
            "recommended_channel":recommendation,"recommended_network_policy":network,
            "recommendation_reason":recommendation_reason,"sol_startup_status":startup,
            "recommendation_is_authorization":False,"local_summary_fallback":True,
            "network_policy":profile.network_policy,"profile_version":profile.version,
            "updated_at":profile.updated_at,"profile_available":profile.available,
            "legacy_compatibility":profile.legacy,"automatic_fallback":False,
            "automatic_dispatch":False,"network_probe_performed":False,
            "authorization":auth,"model_status":modes,
            "statistics_available":state["statistics_available"],
            "cost":{"currency":None,"estimated_amount":None,"pricing_configured":False,
                    "note":"只显示任务输入预算、实际可用 token 计数及尝试记录；模型价格未验证，不估算金额。"},
            "limitations":[
                "保存或推荐模型通道不会授权、联网、派发任务、生成补丁或修改被测项目。",
                "SOL 不可用或回复无法核验时仅显示明确标记的本地静态概括，不自动重试或切换云端模型。",
                "配置不代表连通；当前接口未试连。真实响应凭据与操作员回填分开，外部推理身份及次数未独立核实。",
                "专用千问/API 环境配置可同时存在；未启用专用字段时保留旧共享配置兼容。不自动替换或回退。内网策略仅允许字面量回环地址。",
                "企业文档默认保持本地确定性结果，泛项目授权不允许派发原文。"] +
                (["项目还没有保存模型偏好。已配置 SOL 时优先显示 SOL，仍须授权并确认才会发送。"] if profile.legacy else [])}


def _verify_project(project_id):
    # No file content or credentials required.
    from .v2_projects import get_revision
    get_revision(project_id)


@router.get("/api/v6/projects/{project_id}/model-profile")
def get_profile(project_id:str,request:Request):
    from .v2_agent_analysis import _loopback
    _loopback(request,code="MODEL_PROFILE_LOOPBACK_ONLY",detail="模型通道配置仅允许可信本机查看。")
    _verify_project(project_id)
    return _public(project_id)


@router.put("/api/v6/projects/{project_id}/model-profile")
async def set_profile(project_id:str,body:ProfileInput,request:Request):
    from .v2_agent_analysis import _loopback, revoke_project
    from . import v2_analysis as analysis, dispatch_receipts as receipts
    _loopback(request,code="MODEL_PROFILE_LOOPBACK_ONLY",detail="模型通道配置仅允许可信本机操作。")
    _verify_project(project_id)
    cancelled=[]
    with analysis._db() as db:
        db.execute("BEGIN IMMEDIATE")
        ensure_schema(db)
        existing=policy_for_project(project_id,db)
        if not existing.available:error(503,"MODEL_PROFILE_UNAVAILABLE","模型通道配置不可核验，已停止模型派发。")
        if existing.version!=body.expected_version:error(409,"MODEL_PROFILE_STALE","模型通道已被修改，请刷新后再选择。")
        if existing.legacy or (existing.channel,existing.network_policy)!=(body.channel,body.network_policy):
            db.execute("""INSERT INTO v6_model_profiles VALUES(?,?,?,?,?) ON CONFLICT(project_id) DO UPDATE SET
                        channel=excluded.channel,network_policy=excluded.network_policy,
                        profile_version=excluded.profile_version,updated_at=excluded.updated_at""",
                       (project_id,body.channel,body.network_policy,existing.version+1,utc_now()))
            # Revoke all existing capabilities on a profile change, including
            # an A→B→A sequence. Never interrupt unrelated project jobs.
            revoke_project(db,project_id,reason=CHANGED)
            rows=db.execute("SELECT * FROM v2_analysis_jobs WHERE project_id=? AND status IN ('queued','running')",
                            (project_id,)).fetchall()
            for row in rows:
                jid=row["job_id"]
                cancelled.append(jid)
                import json
                limits=json.loads(row["limitations_json"])+[CHANGED]
                db.execute("""UPDATE v2_analysis_jobs SET status='cancelled',phase='cancelled',
                            finished_at=?,limitations_json=? WHERE job_id=? AND status IN ('queued','running')""",
                           (utc_now(),json.dumps(limits,ensure_ascii=False,separators=(",",":")),jid))
                receipts.record(db,row,"cancelled",validation_status="CANCELLED",evidence={"reason_code":"MODEL_PROFILE_CHANGED"})
    for jid in cancelled:
        task=analysis._TASKS.get((str(data_dir()),jid))
        if task:task.cancel()
    return _public(project_id)
