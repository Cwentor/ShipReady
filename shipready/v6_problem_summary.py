"""Plain-language V6 inspector projection of existing, reverified problem cards.

No new verdict, model call, target execution, source write, patch or judgment
is performed. Current evidence, static candidates, accepted advisory opinion,
future desired behavior and human judgment remain different domains.
"""
from __future__ import annotations

from collections import Counter
from contextlib import closing
import json
import math
import re
import sqlite3

from fastapi import APIRouter, HTTPException, Query, Request

from . import local_analysis as la
from .v2_common import data_dir, error
from .v2_execution import redact

router=APIRouter()
SCHEMA="shipready.problem-summary/v1"
_SCOPE=("project_id","revision","run_id")
_ID=re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")
_PROBLEM=re.compile(r"problem_[0-9a-f]{32}\Z")
_READ_ERRORS=(HTTPException,OSError,ValueError,TypeError,KeyError,sqlite3.Error,la.GatewayError)
_EVIDENCE={
    "CONFIRMED":("VERIFIED_FAILURE","已证实问题","本次结果与经确认的预期不一致，证据已重新核对。"),
    "OBSERVED":("VERIFIED_OBSERVATION","疑似问题","确实观察到了异常或失配；是否违反业务要求还需确认。"),
    "UNVERIFIED":("UNVERIFIED","需要进一步验证","当前没有完整且可重新核对的证据。"),
    "BLOCKED":("BLOCKED","当前无法测试","本次测试未取得可用结果，不能据此判断功能正常或有缺陷。"),
}
_ACTIONS={"open":"打开页面","click":"点击控件","fill":"填写输入项","select":"选择选项","enter":"按回车",
          "reload":"刷新页面","wait":"等待指定结果","resize":"调整窗口","api":"调用已批准接口",
          "read_table":"读取表格","download":"触发下载","client_operation":"执行已批准操作"}
_EVENT_LABELS={"request_failed":"观察到请求失败","api_failed":"观察到接口请求失败","page_error":"观察到页面运行异常"}
_PRIORITY={"CONFIRMED":("HIGH","优先检查","本次已有完整失败证据，先复现并定位。"),
           "OBSERVED":("MEDIUM","建议检查","先确认观察结果是否符合预期，再确定改动范围。"),
           "UNVERIFIED":("UNASSESSED","先补证据","先重新核验运行证据。"),
           "BLOCKED":("UNASSESSED","先恢复测试","先解决测试无法完成的条件。")}


def _rows(value):return [r for r in value if isinstance(r,dict)] if isinstance(value,list) else []


def _ids(value):
    if not isinstance(value,list) or any(not isinstance(v,str) or not _ID.fullmatch(v) for v in value):return []
    return value if len(set(value))==len(value) else []


def _matches(row,scope,keys=_SCOPE):
    return isinstance(row,dict) and all(row.get(k)==scope.get(k) for k in keys)


def _same(a,b):
    try:return la.canonical(a)==la.canonical(b)
    except (ValueError,TypeError,RecursionError):return False


def _text(value,limit=300):
    # Preserve bounded text; never forward credentials, private paths or
    # arbitrary unfiltered external model strings as display prose.
    return la.redacted(str(value),limit) if isinstance(value,(str,int,float,bool)) else ""


def _uniq(values,limit=10):
    out=[]
    for item in values:
        if isinstance(item,str) and item and item not in out:
            out.append(item)
        if len(out)>=limit:break
    return out


def _display(value,known,kind=None):
    if not known:return "尚未确定"
    if value is None:return "空值（null）"
    if type(value) is bool:return "是" if value else "否"
    if type(value) is int:
        return str(value)+(" 分" if kind=="money_cents" else " 条" if kind=="row_count" else "")
    if type(value) is float:return str(value) if math.isfinite(value) else "数值无法显示"
    if isinstance(value,str):return _text(value,200) or "空字符串"
    if isinstance(value,list):
        return f"列表（{len(value)} 项，原始数据见证据）"
    if isinstance(value,dict):
        # Owner-operation counts may be a grouped object; only numeric safe
        # fields are displayed. Never expose arbitrary request or object body.
        simple=[(_text(k,40),v) for k,v in value.items() if isinstance(k,str) and type(v) is int and
                re.fullmatch(r"[A-Za-z0-9_]{1,40}",k)]
        if simple and len(simple)==len(value) and len(simple)<=6:
            labels={"baseline":"初始","after_duplicate":"重复操作后","after_new":"新操作后",
                    "initial_count":"初始记录","after_duplicate_count":"重复操作后记录",
                    "after_new_key_count":"新操作后记录","count":"记录数"}
            return "；".join(f"{labels.get(k,k)}：{v}" for k,v in simple)
        return "对象数据（原始数据见证据）"
    return "尚未确定"


def _pinned_case(run,card):
    rows=[p for p in _rows(run.get("planned_cases")) if p.get("case_id")==card.get("case_id")]
    if (len(rows)!=1 or type(card.get("case_version")) is not int
            or rows[0].get("case_version")!=card["case_version"]):
        return None
    return rows[0]


def _current_evidence(run,card,pin):
    if not pin:return {}
    from .problem_cards import _safe_evidence
    return _safe_evidence(run,(card["case_id"],card["case_version"]))


def _evidence_view(card,available):
    rows=_rows(card.get("evidence"))
    keys=[r.get("evidence_id") for r in rows]
    if not keys or not _ids(keys) or any(k not in available for k in keys):return []
    for row in rows:
        prior=available[row["evidence_id"]]
        if (row.get("kind"),row.get("downloadable"))!=(prior.get("kind"),prior.get("downloadable")):
            return []
    # Return the existing proof reference, not source file paths/receipt capabilities.
    return [dict(available[k]) for k in keys]


def _exact_observation(run,card,evidence_ids):
    rows=[o for o in _rows(run.get("observations"))
          if _matches(o,{**card,"run_id":run["run_id"]},("run_id","revision","case_id","case_version","assertion_id"))
          and o.get("status")=="FAIL"]
    if len(rows)!=1:return None
    obs=rows[0]
    ids=_ids(obs.get("evidence_ids"))
    if (not ids or not set(ids)<=evidence_ids or not _same(redact(obs.get("expected")),card.get("expected"))
            or not _same(redact(obs.get("actual")),card.get("actual"))):
        return None
    return obs


def _event_scope(row,card,available):
    # Context rows in existing problem_cards are already read from the exact
    # run trace; the projected event may omit the outer run/project fields.
    # Any provided scope must match and every cited artifact must still be
    # same-case available in the selected run.
    if any(k in row and row[k]!=card.get(k) for k in _SCOPE+("case_id","case_version")):return False
    ids=_ids(row.get("evidence_ids"))
    if not ids or not set(ids)<=available.keys():return False
    if (row.get("case_id"),row.get("case_version"))==(card["case_id"],card["case_version"]):return True
    # Qualified owner context rows intentionally expose only private receipt
    # metadata. Missing case fields are acceptable only for independently
    # scoped, non-downloadable receipt IDs, not ordinary artifact references.
    return all(available[e].get("downloadable") is False for e in ids) and type(row.get("independent_readback")) is bool


def _owner_counts(run,value):
    manifest=run.get("owner_operation_manifest") or {}
    keys=manifest.get("operation_key_digests")
    if not isinstance(keys,list) or len(keys)!=2 or not isinstance(value,dict) or set(value)!={"baseline","after_duplicate","after_new"}:
        return None
    same,new=keys
    if not isinstance(same,str) or not isinstance(new,str) or same==new:return None
    labels={"baseline":"初始","after_duplicate":"重复操作后","after_new":"新操作后"}
    parts=[]
    for k,label in labels.items():
        counts=value[k]
        if not isinstance(counts,dict) or set(counts)!={same,new} or any(type(n) is not int or n<0 for n in counts.values()):
            return None
        parts.append(f"{label}：原意图 {counts[same]} 条，新意图 {counts[new]} 条")
    return "；".join(parts)


def _phenomenon(run,card,grade,proof,available):
    if grade not in {"CONFIRMED","OBSERVED"} or not proof:
        return {"text":_EVIDENCE[grade][2],"expected_text":"尚未确定","actual_text":"尚未取得可核验数据",
                "difference_text":None,"expectation_known":False,"measured":False}
    allowed={r["evidence_id"] for r in proof}
    obs=_exact_observation(run,card,allowed)
    kind=obs.get("kind") if obs else None
    owner=run.get("owner_operation_manifest") is not None
    event_id=card.get("observation_id")
    # Technical events (403/500 etc.) are objective observations, not
    # automatically functional defects or business rule failures.
    tech=isinstance(card.get("assertion_id"),str) and card["assertion_id"].startswith("event:")
    event_key=card["assertion_id"][6:] if tech else event_id
    rows=[o for o in _rows(card.get("observed_facts")) if _event_scope(o,card,available)
          and o.get("event_id")==event_key]
    event=rows[0] if len(rows)==1 else {}
    expected_known=bool(obs) or (owner and card.get("expected") is not None)
    actual_known=bool(obs) or card.get("actual") is not None
    expected=_display(card.get("expected"),expected_known,kind)
    actual=_display(card.get("actual"),actual_known,kind)
    if owner:
        expected=_owner_counts(run,card.get("expected")) or expected
        actual=_owner_counts(run,card.get("actual")) or actual
    difference=None
    a,b=card.get("actual"),card.get("expected")
    if expected_known and actual_known and type(a) is int and type(b) is int and a!=b and card.get("difference")==a-b:
        unit=" 分" if kind=="money_cents" else " 条" if kind=="row_count" else ""
        difference=("少 " if a<b else "多 ")+str(abs(a-b))+unit
    if tech:
        code=event.get("status_code",event.get("status"))
        if type(code) is int and 400<=code<=599 and a==code:
            actual=f"HTTP {code}"
            text=f"请求返回 HTTP {code}；需确认是否属于预期行为。"
        elif isinstance(a,str) and a in _EVENT_LABELS:
            text=_EVENT_LABELS[a]+"；原因和影响待确认。";actual=_EVENT_LABELS[a]
        else:
            text="观察到运行异常；是否属于预期行为需要进一步核对。"
        expected_known=False;expected="尚未确定";difference=None
    elif expected_known and actual_known:
        text=f"实际结果与预期不一致：预期 {expected}，实际 {actual}。"
        if difference:text+=f"结果{difference}。"
        if grade=="OBSERVED":text+="是否违反已确认业务规则仍待验证。"
    else:text="本轮观察到异常；先核对预期结果及原始证据。"
    return {"text":text,"expected_text":expected,"actual_text":actual,"difference_text":difference,
            "expectation_known":expected_known,"measured":actual_known,"assertion_kind":kind}


def _steps(card,available,grade):
    if grade not in {"CONFIRMED","OBSERVED"}:return []
    out=[]
    for row in _rows(card.get("steps")):
        if not _event_scope(row,card,available):continue
        # Never display filled inputs (login, password, values) as instructions.
        phase={"same_first":"首次提交同一操作","same_second":"再次提交同一操作","new_operation":"提交另一操作",
               "detail":"查看详情"}.get(row.get("phase"))
        action=_ACTIONS.get(row.get("action")) or _ACTIONS.get(row.get("kind")) or phase or "执行已记录步骤"
        target=row.get("target")
        name=""
        if isinstance(target,dict):
            name=_text(target.get("name") or target.get("test_id") or target.get("role"),80)
        elif isinstance(target,str):name=_text(target,80)
        out.append({"text":action+(f"「{name}」" if name else ""),
                    "step_id":row.get("step_id") if isinstance(row.get("step_id"),str) and _ID.fullmatch(row["step_id"]) else None,
                    "evidence_ids":_ids(row.get("evidence_ids"))})
        if len(out)>=12:break
    return out


def _source_candidates(run,card,allowed,grade):
    if grade not in {"CONFIRMED","OBSERVED"}:return {}
    rows=_rows(card.get("source_candidates"))
    counts=Counter(r.get("ref_id") for r in rows if isinstance(r.get("ref_id"),str))
    result={}
    for r in rows:
        ref=r.get("ref_id");ids=_ids(r.get("evidence_ids"))
        start,end=r.get("start_line"),r.get("end_line")
        if (not isinstance(ref,str) or not _ID.fullmatch(ref) or counts[ref]!=1 or not ids or not set(ids)<=allowed
                or r.get("candidate_only") is not True or r.get("source_binding") not in {"verified","unverified"}
                or not isinstance(r.get("path"),str) or not isinstance(r.get("symbol"),str)
                or type(start) is not int or type(end) is not int or not 1<=start<=end):
            continue
        # Re-open the exact bounded source reference after the card join,
        # never promote a stale snapshot or source detail across scopes.
        from .v2_source import get_source_detail,digest
        try:
            detail=get_source_detail(run["run_id"],ref)
            if (not _matches(detail,run,("project_id","revision"))
                or any(detail.get(k)!=r.get(k) for k in ("ref_id","path","symbol","start_line","end_line","snippet_hash"))
                or not isinstance(detail.get("snippet"),str)
                or digest(detail["snippet"])!=r.get("snippet_hash")
                or la.safe_snippet(r["path"],detail["snippet"],max_chars=max(len(detail["snippet"]),1)) is None):
                continue
        except _READ_ERRORS:continue
        if r["source_binding"]=="verified" and run.get("source_binding")!="verified":continue
        result[ref]={k:r.get(k) for k in ("ref_id","path","symbol","start_line","end_line","snippet_hash","basis","source_binding")}
        result[ref].update(reason=_text(r.get("reason"),300),label="可疑代码位置（静态关联）",
                           candidate_only=True,evidence_ids=ids,root_cause_verified=False)
        if len(result)>=3:break
    return result


def _history_for_card(run,card,demo):
    if demo:return {}
    requested={r["job_id"] for r in _rows(card.get("suggestions"))+_rows(card.get("inferences"))
               if isinstance(r.get("job_id"),str) and _ID.fullmatch(r["job_id"])}
    if not requested:return {}
    from .problem_advice import _history
    try:
        return {r["job_id"]:r for r in _history(run) if r.get("job_id") in requested
                and r.get("case_id")==card.get("case_id") and _matches(r,card)}
    except _READ_ERRORS:
        return {}


def _approved_model_row(row,job,key,fields):
    if not job or job.get("task")!=("T4" if key=="suggestions" else "T3"):return False
    entries=_rows((job.get("output") or {}).get(key))
    # A redacted or changed response must never be silently resurrected from
    # another history row or a broader run/case. Exact current payload fields.
    return sum(all(_same(row.get(k),old.get(k)) for k in fields) for old in entries)==1


def _causes(card,candidates,allowed,history,grade):
    if grade not in {"CONFIRMED","OBSERVED"}:return []
    results=[]
    for row in _rows(card.get("inferences")):
        ids=_ids(row.get("evidence_ids"));refs=_ids(row.get("source_ref_ids"))
        if (not ids or not set(ids)<=allowed or not set(refs)<=candidates.keys() or
                not isinstance(row.get("cause"),str)):
            continue
        kind=row.get("kind");job_id=row.get("job_id")
        if kind=="VALIDATED_MODEL_HYPOTHESIS":
            if not _approved_model_row(row,history.get(job_id),"hypotheses",("cause","verify","source_ref_ids","evidence_ids")):
                continue
            label="历史 AI 推测（需要验证）"
        elif kind=="NUMERIC_CORRESPONDENCE":
            label="数值关系线索（需要验证）";job_id=None
        else:continue
        results.append({"kind":kind,"label":label,"text":_text(row["cause"],400),"verify":_text(row.get("verify"),400),
                        "source_ref_ids":refs,"evidence_ids":ids,"job_id":job_id,"root_cause_verified":False})
    referenced={r for item in results for r in item["source_ref_ids"]}
    for ref,row in candidates.items():
        if ref in referenced:continue
        results.append({"kind":"STATIC_CANDIDATE","label":"静态排查线索",
            "text":f"建议检查 {row['symbol']}；它与出错操作存在静态关联，不代表已确认执行到这里。",
            "verify":"在隔离环境复现，核对实际输入、执行顺序与结果。",
            "source_ref_ids":[ref],"evidence_ids":row["evidence_ids"],"root_cause_verified":False})
    return results[:6]


def _exact_before(run,candidate,before,after):
    if candidate.get("source_binding")!="verified" or not isinstance(before,str) or not isinstance(after,str):
        return False
    if not before or before.strip()==after.strip():return False
    from .v2_source import get_source_detail,digest
    try:
        detail=get_source_detail(run["run_id"],candidate["ref_id"])
        if not _matches(detail,run,("project_id","revision")):return False
        if any(detail.get(k)!=candidate.get(k) for k in ("ref_id","path","symbol","start_line","end_line","snippet_hash")):
            return False
        raw=detail["snippet"]
        return (digest(raw)==candidate["snippet_hash"] and raw.count(before)==1
                and la.safe_snippet(candidate["path"],raw,max_chars=max(len(raw),1))==raw
                and la.redacted(before,len(before))==before and la.redacted(after,max(len(after),1))==after)
    except _READ_ERRORS:return False


def _suggestions(run,card,candidates,allowed,history,phenomenon,grade):
    if grade not in {"CONFIRMED","OBSERVED"}:return []
    results=[]
    target=("修改目标：让实际结果与预期「"+phenomenon["expected_text"]+"」一致；尚未验证效果。"
            if phenomenon["expectation_known"] else "修改目标：先确认预期与复现条件；实际效果待验证。")
    for row in _rows(card.get("suggestions")):
        ids=_ids(row.get("evidence_ids"));ref=row.get("source_ref_id");job_id=row.get("job_id")
        if not ids or not set(ids)<=allowed or ref not in candidates or not isinstance(row.get("change"),str):continue
        candidate=candidates[ref];before,after=row.get("before"),row.get("after")
        kind=row.get("kind")
        if kind=="VALIDATED_MODEL_ADVICE":
            if not _approved_model_row(row,history.get(job_id),"suggestions",
                ("source_ref_id","evidence_ids","change","before","after","side_effects","retest_case_ids")):
                continue
            if candidate["source_binding"]!="verified":continue
            if (before is None)!=(after is None):continue
            if before is not None and not _exact_before(run,candidate,before,after):
                # Dropped, not salvaged or promoted to an executable patch.
                continue
            label="历史 AI 修改建议（待人工判断）"
        elif kind=="DETERMINISTIC_REVIEW":
            if before is not None or after is not None:continue
            label="程序排查建议";job_id=None
        else:continue
        risk=_uniq([_text(x,400) for x in row.get("side_effects",[]) if isinstance(x,str)] if isinstance(row.get("side_effects"),list) else [],8)
        results.append({"kind":kind,"label":label,"source_ref_id":ref,"job_id":job_id,
            "change":_text(row["change"],400),"before":before,"after":after,"expected_change":target,
            "reason":candidate.get("reason") or "此处与问题证据存在静态关联，仍需人工核对。",
            "risk":risk or ["修改风险尚未验证，先复测原问题和关联功能。"],
            "risk_origin":"MODEL_ADVISORY" if kind=="VALIDATED_MODEL_ADVICE" else "DETERMINISTIC_GUIDANCE",
            "retest_case_ids":_ids(row.get("retest_case_ids")),"evidence_ids":ids,"applied":False,
            "root_cause_verified":False,"semantic_correctness_verified":False})
    if not results:
        results.append({"kind":"DETERMINISTIC_REVIEW","label":"先补证据","source_ref_id":None,"job_id":None,
            "change":"先核对复现步骤、实际输入与预期；确认需要修改的位置后再做最小改动。",
            "before":None,"after":None,"expected_change":target,"reason":"现有证据不足以安全确定修改位置。","risk":["目前没有可核验的具体代码修改。"],
            "risk_origin":"DETERMINISTIC_GUIDANCE","retest_case_ids":[card["case_id"]],"evidence_ids":sorted(allowed),
            "applied":False,"root_cause_verified":False,"semantic_correctness_verified":False})
    return results[:4]


def _impacts(card,candidates,grade):
    if grade not in {"CONFIRMED","OBSERVED"}:return []
    result=[]
    seen=set()
    for row in _rows(card.get("impact_paths")):
        changed=row.get("changed_object");relation=row.get("relation")
        if (not isinstance(changed,dict) or changed.get("ref_id") not in candidates
                or not _matches(row,card,("project_id","revision")) or row.get("candidate_only") is not True
                or row.get("runtime_execution_confirmed") is not False or not isinstance(relation,dict)):
            continue
        ident=row.get("id")
        if not isinstance(ident,str) or ident in seen:continue
        seen.add(ident)
        conf=row.get("confidence")
        relationship=relation.get("relationship")
        cls=("DIRECT_STATIC" if conf=="direct_static_candidate" and relationship=="direct" else
             "INDIRECT_STATIC" if conf=="indirect_static_candidate" and relationship=="indirect" else "UNKNOWN")
        label={"DIRECT_STATIC":"直接静态依赖","INDIRECT_STATIC":"间接静态依赖","UNKNOWN":"影响待确认"}[cls]
        behavior=row.get("behavior") if isinstance(row.get("behavior"),dict) else {}
        target=_text(behavior.get("target_id") or behavior.get("description"),140)
        text=(f"可能影响 {target}，实际变化待复测。" if cls!="UNKNOWN" and target else
              "目前未能唯一确定受影响功能；不能据此认定没有影响。")
        result.append({"id":ident,"classification":cls,"label":label,"text":text,
            "source_ref_id":changed["ref_id"],"changed_object":redact(changed),"behavior":redact(behavior),
            "relation":redact(relation),"usage":redact(row.get("usage")),
            "regression_case_versions":_version_map(row.get("regression_case_versions")),
            "regression_scope":row.get("regression_scope"),"unknown_reason":_text(row.get("unknown_reason"),200) or None,"candidate_only":True,
            "runtime_execution_confirmed":False})
        if len(result)>=25:break
    return result


def _version_map(value):
    if not isinstance(value,dict):return {}
    return {k:v for k,v in value.items() if isinstance(k,str) and _ID.fullmatch(k) and type(v) is int and v>0}


def _regression(run,card,pin,impacts):
    from .v2_cases import get_case
    original={"case_id":card["case_id"],"case_version":card["case_version"],"title":_text(card.get("title"),180),
              "purpose":"原问题","basis":"original_failure","status":"PINNED_VERSION" if pin else "VERSION_UNAVAILABLE"}
    precise=[];expanded=[]
    source=card.get("regression") if isinstance(card.get("regression"),dict) else {}
    # Reuse only retained candidate path versions, not run-wide fuzzy relations.
    precise_supported={(cid,v) for path in impacts if path.get("regression_scope")=="precise_static"
                       for cid,v in path["regression_case_versions"].items()}
    supported=precise_supported | {(cid,v) for path in impacts if path.get("regression_scope")=="expanded_or_ambiguous"
                                    for cid,v in path["regression_case_versions"].items()}
    seen={card["case_id"]}
    for key,target,basis,label in (("precise_case_versions",precise,"precise_static","直接相关测试"),
                              ("expanded_case_versions",expanded,"expanded_or_ambiguous","其他建议测试")):
        for cid,v in _version_map(source.get(key)).items():
            if cid in seen or (cid,v) not in (precise_supported if basis=="precise_static" else supported):continue
            seen.add(cid);title="固定用例待核对";status="VERSION_UNAVAILABLE"
            try:
                case=get_case(cid,v)
                if (case.get("project_id"),case.get("case_id"),case.get("case_version"))==(run["project_id"],cid,v):
                    title=_text(case.get("title"),180) or title
                    if case.get("review_state")=="approved":status="PINNED_VERSION"
            except _READ_ERRORS:pass
            target.append({"case_id":cid,"case_version":v,"title":title,"purpose":label,"basis":basis,"status":status})
    return {"original":original,"precise":precise,"expanded":expanded,"auto_execute":False}


def _original_scope(content,allowed,refs):
    # Whole original opinion is exposed only when entirely bound to this card.
    # Otherwise retain existing task-history reference, never partial rescue.
    if not isinstance(content,dict):return False
    for key in ("facts","hypotheses","suggestions"):
        value=content.get(key,[])
        if not isinstance(value,list):return False
        for r in value:
            if not isinstance(r,dict):return False
            evidence=_ids(r.get("evidence_ids"))
            if not evidence or not set(evidence)<=allowed:return False
            sids=r.get("source_ref_ids",[])
            if not isinstance(sids,list) or (sids and not _ids(sids)) or not set(sids)<=refs:return False
            if "source_ref_id" in r and r["source_ref_id"] not in refs:return False
    traces=content.get("trace_evidence_ids",[])
    if not isinstance(traces,list) or (traces and not _ids(traces)) or not set(traces)<=allowed:return False
    try:la._safe_output(content)
    except _READ_ERRORS:return False
    return True


def _opinion_views(history,causes,suggestions,allowed,candidates):
    ids={r["job_id"] for r in causes+suggestions if r.get("job_id")}
    if not ids:return []
    from .v6_model_profile import original_opinion
    path=data_dir()/"upgrade.sqlite3"
    out=[]
    for jid in sorted(ids):
        row=history.get(jid)
        if not row:continue
        original=None;state="NOT_RECORDED"
        try:
            if path.is_file() and not path.is_symlink():
                with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.5)) as db:
                    db.row_factory=sqlite3.Row
                    db.execute("PRAGMA query_only=ON")
                    saved=original_opinion(db,row)
                    if saved is not None:
                        if _original_scope(saved.get("content"),allowed,set(candidates)):
                            original=saved;state="AVAILABLE"
                        else:state="OUTSIDE_CARD_SCOPE"
        except _READ_ERRORS:
            state="UNAVAILABLE"
        out.append({"job_id":jid,"provider":row["provider"],"task":row["task"],"label":"历史已接受的 AI 意见（不是实测事实）",
            "original_model_opinion":original,"original_status":state,"advisory_only":True,"observed_fact":False,
            "external_model_identity_verified":False,
            "history_path":"/api/v2/analysis/"+("agent/jobs/" if jid.startswith("agentanalysis_") else "")+jid})
    return out


def _judgment(card,available):
    # Do not call judgment GET: its existing storage initializes tables.
    # This view must not create a DB or write/alter a human opinion.
    result={"decision":"PENDING","label":"待人工判断","version":0,"note":"","updated_at":None,
            **{k:card[k] for k in _SCOPE+("problem_id",)},"record_kind":"HUMAN_JUDGMENT",
            "alters_evidence":False,"evidence_available":available,"storage_available":True}
    path=data_dir()/"v6-judgments.sqlite3"
    try:
        if path.is_symlink():raise OSError
        if not path.exists():return result
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.5)) as db:
            db.row_factory=sqlite3.Row;db.execute("PRAGMA query_only=ON")
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='judgment_history' AND type='table'").fetchone():
                return result
            row=db.execute("""SELECT version,decision,note,updated_at FROM judgment_history
                 WHERE project_id=? AND revision=? AND problem_id=? AND run_id=?
                 ORDER BY version DESC LIMIT 1""",(card["project_id"],card["revision"],card["problem_id"],card["run_id"])).fetchone()
            labels={"PENDING":"待人工判断","CONFIRMED":"人工确认","NEEDS_EVIDENCE":"需要更多证据","DEFERRED":"暂不处理"}
            if row:
                if row["decision"] not in labels or type(row["version"]) is not int or row["version"]<1:raise ValueError
                result.update(dict(row),label=labels[row["decision"]])
    except _READ_ERRORS:
        result.update(decision="UNKNOWN",label="人工判断当前无法读取",storage_available=False)
    return result


def _ai_state(project_id,demo,opinion_count):
    base={"new_model_calls":0,"automatic_dispatch":False,"automatic_fallback":False,
          "saved_opinion_count":opinion_count,"label":"本次没有调用模型；问题事实独立保留。"}
    if demo:
        return {**base,"channel":"OFFLINE","channel_label":"演示模式 · AI关闭","model_status":[],"legacy_compatibility":False}
    from .v6_model_profile import _public
    try:profile=_public(project_id)
    except _READ_ERRORS:
        return {**base,"channel":"UNKNOWN","channel_label":"模型设置当前不可核验","model_status":[]}
    labels={"OFFLINE":"AI关闭","LOCAL_QWEN":"本地千问","API":"API 模型","SOL":"SOL"}
    states={"AVAILABLE":"可查看离线结果","DISABLED":"未启用","BLOCKED":"当前不可用",
            "CONFIGURED_UNVERIFIED":"已配置，尚未确认连接","OPERATOR_REQUIRED":"需手动提交工单"}
    activities={"UNKNOWN":"调用记录不可读","NO_ATTEMPT_RECORDED":"没有已记录调用",
        "REQUEST_ATTEMPT_RECORDED":"已记录发起请求","OPERATOR_SUBMISSION_RECORDED":"已收到人工工单回复",
        "VALIDATED_RESPONSE_RECORDED":"已有通过校验的回复"}
    modes=[]
    for mode in _rows(profile.get("model_status")):
        if not mode.get("selected"):continue
        modes.append({k:mode.get(k) for k in ("mode","channel","state","reason_code","probe_status","activity_state",
                     "policy_permitted","configuration_source","reachable")}|{
            "configuration_label":states.get(mode.get("state"),"状态未知"),
            "probe_label":"尚未测试连接" if mode.get("probe_status")=="NOT_PERFORMED" else "连接状态待确认",
            "activity_label":activities.get(mode.get("activity_state"),"调用情况未知"),
            "external_model_identity_verified":False})
    return {**base,"channel":profile["channel"],"channel_label":"尚未选择AI通道" if profile.get("legacy_compatibility") else labels.get(profile["channel"],"未知"),
            "legacy_compatibility":profile.get("legacy_compatibility",False),"model_status":modes,
            "authorization":profile.get("authorization")}


def _comparison_rows(run,other,rows):
    from .problem_cards import _safe_evidence
    result=[]
    for row in _rows(rows):
        cid,v=row.get("case_id"),row.get("case_version")
        status=row.get("classification")
        original_ids=_ids(row.get("baseline_evidence_ids"));current_ids=_ids(row.get("current_evidence_ids"))
        # Existing case-level compare can omit changed definitions and lost
        # artifacts. Do not allow a fresh evidence loss to leave a pass label.
        pinned=_pinned_case(run,row) if isinstance(cid,str) and type(v) is int else None
        current_pin=_pinned_case(other,row) if pinned else None
        a=[x for x in _rows(run.get("cases")) if x.get("case_id")==cid and x.get("case_version")==v]
        b=[x for x in _rows(other.get("cases")) if x.get("case_id")==cid and x.get("case_version")==v]
        valid=(pinned and current_pin and isinstance(row.get("rule_digest"),str) and bool(row["rule_digest"])
               and pinned.get("rule_digest")==current_pin.get("rule_digest")==row["rule_digest"]
               and len(a)==len(b)==1 and row.get("baseline_status")==a[0].get("status")
               and row.get("current_status")==b[0].get("status") and original_ids and current_ids
               and set(original_ids)<=_safe_evidence(run,(cid,v)).keys()
               and set(current_ids)<=_safe_evidence(other,(cid,v)).keys()
               and status in {"FAIL_TO_PASS","REGRESSION","UNCHANGED_PASS","STILL_FAILING"})
        if not valid:
            result.append({"case_id":cid,"purpose":row.get("purpose"),"classification":"INCOMPARABLE",
                          "independent_rule_reverified":False})
        else:
            result.append(redact(row))
    return result


def _comparison_observation_valid(run,card,value,status):
    from .problem_cards import _safe_evidence
    rows=[o for o in _rows(run.get("observations")) if _matches(o,
        {"run_id":run["run_id"],"revision":run["revision"],"case_id":card["case_id"],
         "case_version":card["case_version"],"assertion_id":card.get("assertion_id")},
        ("run_id","revision","case_id","case_version","assertion_id"))]
    if len(rows)!=1:return False
    row=rows[0];ids=_ids(row.get("evidence_ids"))
    return (row.get("status")==status and bool(ids) and set(ids)<=_safe_evidence(run,(card["case_id"],card["case_version"])).keys()
            and _same(redact(row.get("actual")),value))


def _retest(run,card,suggestions,candidates,other):
    out={"status":"NOT_RUN","label":"尚未执行复测","patch_bound":False,"case_results":[],"semantic_correctness_verified":False}
    behavior=None
    if other is None:return out,behavior
    out.update(run_id=other["run_id"],revision=other["revision"],status="UNVERIFIED",label="复测证据待核验")
    r=card.get("retest") if isinstance(card.get("retest"),dict) else {}
    if r.get("status")=="VERIFIED_ISOLATED_COMPARISON" and (r.get("run_id"),r.get("revision"))==(other["run_id"],other["revision"]):
        rows=_comparison_rows(run,other,r.get("case_results"))
        out["case_results"]=rows
        primary=next((x for x in rows if x.get("case_id")==card["case_id"] and x.get("case_version")==card["case_version"]),None)
        if primary and primary.get("baseline_status")=="FAIL" and primary.get("current_status") in {"PASS","FAIL"}:
            out.update(status=r["status"],label="已核验隔离版本对照",limitations=redact(r.get("limitations",[])))
            patch=r.get("patch_reference")
            if r.get("patch_bound") is True and isinstance(patch,dict):
                ref=candidates.get(patch.get("source_ref_id"))
                if (ref and (patch.get("path"),patch.get("snippet_hash"))==(ref["path"],ref["snippet_hash"])
                    and any(s["kind"]=="VALIDATED_MODEL_ADVICE" and s["before"] is not None and
                        (s.get("job_id"),s.get("source_ref_id"))==(patch.get("job_id"),patch.get("source_ref_id")) for s in suggestions)):
                    out["patch_bound"]=True;out["patch_reference"]=redact(patch)
    c=card.get("observed_comparison")
    if (isinstance(c,dict) and c.get("status")=="VERIFIED_BEHAVIOR_COMPARISON"
            and (c.get("baseline_run_id"),c.get("baseline_revision"),c.get("current_run_id"),c.get("current_revision"),
                c.get("case_version"),c.get("assertion_id"))==
            (card["run_id"],card["revision"],other["run_id"],other["revision"],card["case_version"],card.get("assertion_id"))
            and c.get("baseline_status") in {"PASS","FAIL"} and c.get("current_status") in {"PASS","FAIL"}
            and _comparison_observation_valid(run,card,c.get("baseline_actual"),c["baseline_status"])
            and _comparison_observation_valid(other,card,c.get("current_actual"),c["current_status"])):
        behavior=redact(c)|{"label":"同一固定断言的修改前后实测对比","root_cause_confirmed":False,
                            "business_certification":False,"patch_bound":False}
    return out,behavior


def project_summary(run,card,*,other=None,demo=False):
    """Internal projection only. Caller must supply card from the scoped
    server-owned problem_cards service, never client-submitted observations."""
    if not _matches(card,run):error(404,"PROBLEM_SUMMARY_SCOPE_MISMATCH","这个问题不属于所选运行和版本。")
    if other is not None and (other.get("project_id")!=run.get("project_id") or other.get("run_id")==run.get("run_id")):
        error(404,"PROBLEM_SUMMARY_RETEST_SCOPE_MISMATCH","所选复测不属于同一项目的另一运行。")
    pin=_pinned_case(run,card);available=_current_evidence(run,card,pin)
    proof=_evidence_view(card,available)
    grade=card.get("status_group") if card.get("status_group") in _EVIDENCE else "UNVERIFIED"
    if grade in {"CONFIRMED","OBSERVED"} and not proof:grade="UNVERIFIED"
    if grade=="CONFIRMED":
        from .problem_cards import _qualified_failure
        if not _qualified_failure(run,(card["case_id"],card["case_version"]),card.get("assertion_id")):grade="UNVERIFIED"
    if grade in {"UNVERIFIED","BLOCKED"}:proof=[]
    allowed={r["evidence_id"] for r in proof}
    phenomenon=_phenomenon(run,card,grade,proof,available)
    candidates=_source_candidates(run,card,allowed,grade)
    history=_history_for_card(run,card,demo) if proof else {}
    causes=_causes(card,candidates,allowed,history,grade)
    suggestions=_suggestions(run,card,candidates,allowed,history,phenomenon,grade)
    impacts=_impacts(card,candidates,grade)
    regression=_regression(run,card,pin,impacts)
    retest,behavior=_retest(run,card,suggestions,candidates,other) if proof else _retest(run,card,[],{},None)
    opinions=_opinion_views(history,causes,suggestions,allowed,candidates)
    unknowns=["实际代码根因尚未证实。","当前没有足够业务信息评估真实严重程度。"]
    if not candidates:unknowns.append("没有可核验的具体代码位置。")
    elif any(c["source_binding"]!="verified" for c in candidates.values()):
        unknowns.append("固定源码与实际运行部署的对应关系未核验。")
    if not impacts or any(p["classification"]=="UNKNOWN" for p in impacts):
        unknowns.append("其他受影响功能仍需核对。")
    if retest["status"]!="VERIFIED_ISOLATED_COMPARISON" and not behavior:
        unknowns.append("建议修改后的实际效果尚未验证。")
    dims=_rows(card.get("unverified_dimensions"))
    unknowns.extend(_text(d.get("reason"),180) for d in dims[:3] if d.get("reason"))
    limitations=[_text(x,300) for x in card.get("limitations",[]) if isinstance(x,str)] if isinstance(card.get("limitations"),list) else []
    level,label,reason=_EVIDENCE[grade];priority,priority_label,priority_reason=_PRIORITY[grade]
    return {"schema":SCHEMA,**{k:card[k] for k in _SCOPE+("problem_id","case_id","case_version")},
        "title":_text(card.get("title"),180) or "当前测试问题","status_group":grade,"headline":phenomenon["text"],
        "phenomenon":phenomenon,
        "severity":{"level":"UNASSESSED","label":"严重程度待评估","basis":"BUSINESS_IMPACT_NOT_COLLECTED",
                    "reason":"缺少经确认的实际业务损失或严重等级；检查优先级不代表业务严重程度。"},
        "review_priority":{"level":priority,"label":priority_label,"reason":priority_reason,"basis":"EVIDENCE_FIRST_REVIEW_ORDER"},
        "evidence_grade":{"level":level,"label":label,"reason":reason},"evidence":proof,
        "reproduction_steps":_steps(card,available,grade),"possible_causes":causes,
        "source_candidates":list(candidates.values()),"suggestions":suggestions,"impacts":impacts,
        "regression":regression,"retest":retest,"observed_comparison":behavior,"unknowns":_uniq(unknowns,8),
        "model_opinions":opinions,"judgment":_judgment(card,bool(proof)),
        "ai":_ai_state(card["project_id"],demo,len(opinions)),
        "technical_details":{"original_status_group":card.get("status_group"),"assertion_id":card.get("assertion_id"),
                             "observation_id":card.get("observation_id"),"recorded_status":card.get("recorded_status"),
                             "verification_status":card.get("verification_status"),"limitations":limitations,
                             "unverified_dimensions":redact(dims),"source_proposal_only":True},
        "model_calls":0,"auto_apply":False,"auto_execute":False,"runtime_root_cause_confirmed":False}


def problem_summary_for_run(run_id:str,problem_id:str,*,project_id:str|None=None,revision:str|None=None,
                            retest_run_id:str|None=None,demo=False):
    from .v2_runs import get_run
    from .problem_cards import problem_cards
    if not isinstance(run_id,str) or not _ID.fullmatch(run_id) or not isinstance(problem_id,str) or not _PROBLEM.fullmatch(problem_id):
        error(404,"PROBLEM_SUMMARY_NOT_FOUND","没有找到该运行中的问题。")
    run=get_run(run_id)
    if run.get("run_id")!=run_id or (project_id is not None and run.get("project_id")!=project_id) or (
            revision is not None and run.get("revision")!=revision):
        error(404,"PROBLEM_SUMMARY_SCOPE_MISMATCH","该运行不属于所选项目或版本。")
    if run.get("status") in {"QUEUED","RUNNING"}:error(409,"PROBLEM_SUMMARY_RUN_ACTIVE","测试还没完成，暂时不能给出问题解释。")
    other=None
    if retest_run_id is not None:
        if not _ID.fullmatch(retest_run_id) or retest_run_id==run_id:
            error(422,"PROBLEM_SUMMARY_RETEST_INVALID","请选择同项目的另一轮已完成测试。")
        other=get_run(retest_run_id)
        if other.get("run_id")!=retest_run_id or other.get("project_id")!=run.get("project_id"):
            error(404,"PROBLEM_SUMMARY_RETEST_SCOPE_MISMATCH","所选复测不属于本项目。")
        if other.get("status") in {"QUEUED","RUNNING"}:error(409,"PROBLEM_SUMMARY_RETEST_ACTIVE","所选复测还没完成。")
    result=problem_cards(run_id,include_analysis=True,retest_run_id=retest_run_id)
    if not _matches(result,run):error(409,"PROBLEM_SUMMARY_SCOPE_MISMATCH","本轮问题资料未能对应同一运行。")
    matches=[r for r in _rows(result.get("cards")) if r.get("problem_id")==problem_id]
    if len(matches)!=1 or not _matches(matches[0],run):
        error(404,"PROBLEM_SUMMARY_NOT_FOUND","该问题当前无法核验，可能需要重新读取问题清单。")
    # Recheck scope and verified evidence after assembling candidates so a
    # concurrent damaged/withdrawn artifact cannot leave stale advice visible.
    current=get_run(run_id)
    if not _matches(current,run):error(409,"PROBLEM_SUMMARY_SCOPE_MISMATCH","运行资料发生变化，请重新验证。")
    if other is not None:
        reread=get_run(retest_run_id)
        if not _matches(reread,other):error(409,"PROBLEM_SUMMARY_RETEST_SCOPE_MISMATCH","复测资料发生变化，请重新选择。")
        other=reread
    summary=project_summary(current,matches[0],other=other,demo=demo)
    summary["technical_details"]["projection_limitations"]=redact(result.get("limitations",[]))
    return summary


@router.get("/api/v6/runs/{run_id}/problem-summary")
def get_problem_summary(run_id:str,request:Request,problem_id:str=Query(min_length=1,max_length=128),
                        project_id:str|None=Query(default=None,max_length=128),
                        revision:str|None=Query(default=None,max_length=128),
                        retest_run_id:str|None=Query(default=None,max_length=128)):
    from .v2_agent_analysis import _loopback
    _loopback(request,code="PROBLEM_SUMMARY_LOOPBACK_ONLY",detail="问题解释只允许在本机工作台查看。")
    auth=getattr(request.app.state,"auth",None)
    return problem_summary_for_run(run_id,problem_id,project_id=project_id,revision=revision,
        retest_run_id=retest_run_id,demo=getattr(auth,"mode",None)=="demo")
