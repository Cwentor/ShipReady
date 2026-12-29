"""One explicitly consented SOL brief; local facts and model advice stay distinct.

Outbound data is a closed vocabulary of built-in rule descriptions, bounded
counts and ephemeral finding aliases. No project names, source, identifiers,
screenshots, business values, document text, credentials or search text leave
this route. A failed invocation never retries, changes provider or becomes a
verified defect. The complete local report and session are bound by digest.
"""
from __future__ import annotations

from collections import Counter, OrderedDict
import json
import re
import secrets
import threading
import time
from typing import Annotated

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from starlette.concurrency import run_in_threadpool

from . import sol, v6_model_profile as profiles, v6_source_review as review
from .local_analysis import canonical, digest
from .v2_agent_analysis import _loopback
from .v2_common import error

router = APIRouter(prefix="/api/v6/projects/{project_id}/revisions/{revision}/sol-brief")
_tickets: OrderedDict[str, tuple[float, str]] = OrderedDict()
_lock = threading.Lock()
_TTL = 180
_GLOBAL = ("summary", "impact", "next_step")
_ITEM = ("problem", "impact", "cause", "suggested_change", "related_impact", "how_verify")
_SCHEMA = sol.strict_schema({"type": "object", "properties": {
    **{k: {"type": "string"} for k in _GLOBAL},
    "items": {"type": "array", "items": {"type": "object", "properties": {
        "ref": {"type": "string"}, **{k: {"type": "string"} for k in _ITEM}}}}
}})
_PROMPT = (
    "你是软件静态审阅说明助手。仅按下方 JSON 给出中文概括；只返回指定 JSON，禁止工具。"
    "这不是实际运行、业务验收或缺陷根因确认。不要猜测具体业务、文件、代码、行号、数据、"
    "数据库、登录、接口实现、截图或测试结果。summary 说明当前范围最值得留意的风险，"
    "impact 描述可能现象，next_step 提出优先手工复测步骤。"
    "items 必须按 ref 覆盖每个别名且仅一次，不能添加遗漏之外的疑点。每项分别说明"
    "problem 疑点、impact 现象、cause 候选机制、suggested_change 建议方向而非补丁、"
    "related_impact 可能受影响的行为而非已定位功能、how_verify 手工复测。"
    "每段一句，不超过六十字；summary、impact、problem、cause、related_impact 必须含“可能”。"
    "只能使用内置风险类别和静态限制，不能将建议写成事实。\n"
)
_COVER_COUNTS = ("selected_file_count", "scanned_file_count", "examined_async_functions",
                 "finding_count", "omitted_file_count")
# Program-owned wording: never auto-generate business data or a source patch.
_LOCAL_DETAIL = {
    "ASYNC_MISSING_ERROR_SCOPE": (
        "切换后可能显示旧请求的失败提示。", "新记录的页面可能被旧报错干扰。",
        "先切到另一条记录，再使前一次请求延迟失败，观察当前状态是否一致。"),
    "ASYNC_IDENTITY_ONLY_SUCCESS": (
        "同一对象刷新后可能重新出现旧结果。", "同一对象的显示状态可能不再对应最新请求。",
        "连续读取同一对象，使后一次先返回，检查两次结束后是否仍显示最新结果。"),
    "ASYNC_MISSING_SUCCESS_SCOPE": (
        "切换后可能显示上一对象的内容。", "当前对象与结果显示可能不一致。",
        "快速切换两个对象，使前一次请求延迟成功，核对当前对象与结果。"),
    "ASYNC_IDENTITY_ONLY_ERROR": (
        "刷新成功后可能迟到旧失败提示。", "当前成功状态可能被前一次错误覆盖。",
        "连续读取同一对象，使后一次先成功、前一次后失败，检查错误状态。"),
}


class Selection(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    scope: str = Field(min_length=1, max_length=600)
    finding_ids: list[Annotated[str, StringConstraints(pattern=r"^source_review_[0-9a-f]{32}$")]] = Field(
        min_length=1, max_length=30
    )


class Confirmation(Selection):
    token: str = Field(pattern=r"^[0-9a-f]{64}$")
    cloud_consent: bool


def _session(request: Request) -> str:
    _loopback(request, detail="只能在本机工作台生成概括。")
    auth = getattr(request.app.state, "auth", None)
    if getattr(auth, "mode", None) != "personal":
        error(403, "BRIEF_PERSONAL_ONLY", "仅个人工作台支持 SOL 概括。")
    active = auth._session(request)
    if not active or not auth._csrf_valid(request, active):
        error(403, "BRIEF_SESSION_REQUIRED", "登录已失效，请重新打开工作台。")
    # Include the data/profile scope even if two independent app instances
    # happened to reuse the same project, revision or session representation.
    from .v2_common import data_dir
    return digest([active[0], str(data_dir())])


def _policy(project_id):
    profile = profiles.policy_for_project(project_id)
    auth = profiles._authorization(project_id, profile)
    try:
        settings = sol.SolSettings.configured()
        reason = ""
    except sol.SolError as exc:
        settings = None
        reason = str(exc)
    needs_profile = profile.legacy or not profile.permits("sol")
    needs_authorization = not auth["project_authorized"]
    if auth["document_local_only"] or not profile.available:
        reason = "项目包含受保护的文档或无法核验权限，仅显示本地分析。"
    elif not reason and needs_profile:
        reason = "请先选择 SOL 通道并允许明确授权的外部派发。"
    elif not reason and needs_authorization:
        reason = "请先确认项目分析授权。"
    state = dict(allowed=not reason, reason=reason, needs_profile=needs_profile,
                 needs_authorization=needs_authorization, configured=settings is not None)
    binding = digest([profile.binding, auth, settings.cache_fields() if settings else None])
    return state, binding, settings


def _stale():
    error(409, "BRIEF_STALE", "预览已失效，或分析范围、授权已变化。请刷新后重新预览。")


def _coverage(report, count):
    raw = report.get("coverage")
    # Unknown coverage is not zero or complete. Only bounded actual reported
    # counts may leave the device. No paths, function names or omitted text.
    raw = raw if isinstance(raw, dict) else {}
    counts = {k:raw[k] if type(raw.get(k)) is int and 0 <= raw[k] <= 1_000_000 else None
              for k in _COVER_COUNTS}
    if counts["finding_count"] not in (None,count):
        _stale()
    counts["finding_count"] = count
    return {**counts, "scan_complete_for_rules":raw.get("scan_complete_for_rules") is True,
            "runtime_coverage_confirmed":False,
            "scope_is_full_business_coverage":False}


def _item_bound(row, advice):
    rule = review._RULES[row["rule_id"]]
    return {**advice, "summary":advice["problem"], "next_step":advice["how_verify"],
            "finding_id":row["id"], "rule_id":row["rule_id"], "severity":rule[1],
            "source_ref_digest":digest([row["project_id"],row["revision"],row["id"],row["rule_id"],row["source"]]),
            "evidence_kind":"STATIC_HYPOTHESIS","advisory_only":True,
            "observed_fact":False,"runtime_verified":False}


def _local_item(row):
    rule = review._RULES[row["rule_id"]]
    problem, impact, verify = _LOCAL_DETAIL[row["rule_id"]]
    return _item_bound(row, {"problem":problem,"impact":impact,
        "cause":"静态规则提示的候选机制："+rule[2],"suggested_change":rule[3],
        "related_impact":"可能影响切换、重复加载及共享状态更新；关联业务范围仍待核对。",
        "how_verify":verify})


def _review(project_id, revision, body):
    report = review.review_source(project_id, revision, body.scope)
    rows = report["findings"]
    if (report["project_id"] != project_id or report["revision"] != revision or
            report["scope"] != body.scope or report["ruleset"] != review.RULESET or
            [r["id"] for r in rows] != body.finding_ids or len(set(body.finding_ids)) != len(rows)):
        _stale()
    counts = Counter()
    external = []
    for i,row in enumerate(rows,1):
        src = row["source"]
        if (row["rule_id"] not in review._RULES or row["rule_id"] not in _LOCAL_DETAIL
                or row["evidence_kind"] != "STATIC_HYPOTHESIS" or src["snapshot_bytes_verified"] is not True
                or any(r["project_id"] != project_id or r["revision"] != revision for r in (row, src))):
            _stale()
        rule = review._RULES[row["rule_id"]]
        counts[rule[0]] += 1
        external.append({"ref":f"F{i:03d}","risk_type":rule[0],"severity":rule[1],
                         "static_pattern":rule[2],"candidate_change":rule[3],
                         "manual_check":_LOCAL_DETAIL[row["rule_id"]][2]})
    coverage = _coverage(report,len(rows))
    local_items = [_local_item(r) for r in rows]
    priority = sorted(range(len(rows)),key=lambda i:(review._RULES[rows[i]["rule_id"]][1]!="HIGH",i))[:3]
    local = {"summary":f"当前选定范围有 {len(rows)} 个静态疑点，尚未确认真实缺陷。",
             "impact":"旧响应或旧错误可能覆盖新状态，具体功能及业务影响仍待实测。",
             "next_step":local_items[priority[0]]["how_verify"],"items":local_items,
             "coverage":coverage,"priority_finding_ids":[rows[i]["id"] for i in priority],
             "unverified":"只检查选定范围内受支持的静态规则，未知业务、未扫描功能及其他场景仍须验收。"}
    prompt = _PROMPT + canonical({"risk_counts":dict(counts),"coverage":coverage,
                                  "evidence_kind":"STATIC_HYPOTHESIS", "items":external})
    return prompt, digest([report,prompt,_SCHEMA,sol._EXEC_ARGS]), local, rows


def _reserve(binding):
    token = secrets.token_hex(32)
    with _lock:
        while len(_tickets) >= 128:
            _tickets.popitem(last=False)
        _tickets[token] = (time.monotonic() + _TTL, binding)
    return token


def _consume(token):
    with _lock:
        ticket = _tickets.pop(token, None)
    if ticket is None or ticket[0] <= time.monotonic():
        _stale()
    return ticket


@router.post("/preview")
def preview(project_id: str, revision: str, body: Selection, request: Request):
    session = _session(request)
    state, policy, _ = _policy(project_id)
    prompt, proof, local, _ = _review(project_id, revision, body)
    answer = dict(**state, model=sol.MODEL,payload="",token=None,project_id=project_id,
                  revision=revision,scope=body.scope,finding_ids=body.finding_ids,
                  local_summary=local,automatic_dispatch=False)
    if state["allowed"]:
        answer.update(payload=prompt,token=_reserve(digest([session,policy,proof])))
    return answer


def _unique(pairs):
    obj = dict(pairs)
    if len(pairs) != len(obj):
        raise ValueError
    return obj


# Model content is an opinion, never an observed fact. Reject obvious file,
# business/runtime claims, executable syntax, certainty and unsafe markup.
_BANNED = re.compile(r"已确认|已实测|已验证|已修复|已通过|一定会|必然|确定是|已证实|根因是|根因已|百分之百|已截图|截图显示|运行结果|测试结果|源码行|文件名|数据库|Redis|MySQL|登录|支付|订单|车辆|密码|API密钥|https?",re.I)
_TEXT_ALLOWED = re.compile(r"[\u4e00-\u9fff A-Za-z0-9，。、；！？：‘’“”（）,.!?()\-]+")


def _text(value, uncertain):
    if (not isinstance(value,str) or not 2 <= len(value.strip()) <= 90
            or not _TEXT_ALLOWED.fullmatch(value) or not re.search(r"[\u4e00-\u9fff]",value)
            or _BANNED.search(value) or (uncertain and "可能" not in value)):
        raise ValueError
    return value.strip()


def _validate(raw, rows):
    try:
        if not isinstance(raw,str) or len(raw)>22000:
            raise ValueError
        out=json.loads(raw,object_pairs_hook=_unique)
        if type(out) is not dict or set(out)!=set(_GLOBAL)|{"items"}:
            raise ValueError
        result={k:_text(out[k],k!="next_step") for k in _GLOBAL}
        items=out["items"]
        aliases={f"F{i:03d}":row for i,row in enumerate(rows,1)}
        if type(items) is not list or len(items)!=len(aliases):raise ValueError
        by_ref={}
        for item in items:
            if type(item) is not dict or set(item)!=set(_ITEM)|{"ref"}:raise ValueError
            ref=item["ref"]
            if type(ref) is not str or ref not in aliases or ref in by_ref:raise ValueError
            advice={k:_text(item[k],k not in {"suggested_change","how_verify"}) for k in _ITEM}
            by_ref[ref]=_item_bound(aliases[ref],advice)
        result["items"]=[by_ref[ref] for ref in aliases]
        return result
    except (ValueError,TypeError,RecursionError):
        return None


@router.post("/confirm")
async def confirm(project_id: str, revision: str, body: Confirmation, request: Request):
    session = _session(request)
    if body.cloud_consent is not True:
        error(403, "BRIEF_CONSENT_REQUIRED", "本次请求没有获得明确授权。")
    expiry,binding = _consume(body.token)
    prompt,proof,local,rows = await run_in_threadpool(_review,project_id,revision,body)
    state,policy,settings = _policy(project_id)
    if (not state["allowed"] or session!=_session(request) or expiry<=time.monotonic()
            or binding!=digest([session,policy,proof])):
        _stale()
    result=None;reason_code=None;reason=""
    try:
        raw=await sol.invoke(settings,prompt,_SCHEMA)
        result=_validate(raw,rows)
        if result is None:
            reason_code="BRIEF_INVALID";reason="SOL 回复不符合结构或引用契约，未采用。"
    except sol.SolError as exc:
        reason_code=exc.code;reason=str(exc)
    except (OSError,RuntimeError,ValueError):
        reason_code="BRIEF_UNAVAILABLE";reason="SOL 暂时不可用，未重试。"
    current,after,_=_policy(project_id)
    # Recheck the actual fixed report, source and session after the one attempt.
    # No late answer or fallback from another scope can be returned as current.
    _,after_proof,_,_=await run_in_threadpool(_review,project_id,revision,body)
    if not current["allowed"] or policy!=after or session!=_session(request) or after_proof!=proof:
        _stale()
    accepted=result is not None
    return {**local,**(result or {}),"model":sol.MODEL if accepted else None,
            "status":"SOL_ADVISORY" if accepted else "LOCAL_FALLBACK",
            "model_attempted":True,"model_used":accepted,"dispatch_attempts":1,
            "reason_code":reason_code,"reason":reason,"automatic_retry":False,
            "advisory_only":True,"project_id":project_id,"revision":revision,
            "scope":body.scope,"finding_ids":body.finding_ids}
