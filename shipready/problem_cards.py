"""Local, read-only problem cards: join exact scoped evidence, not similar text.

No automatic model request, target action, patch application or business verdict
is made here. Authoritative verdicts and proof remain in the existing domain
services; a missing/unverifiable component is visible as a limitation.
"""
from __future__ import annotations

from hashlib import sha256
import json
from typing import Any
from fastapi import APIRouter
from .v2_common import error
from .v2_execution import redact

router=APIRouter()
_SCHEMA="shipready.problem-cards/v1"
_SCOPE=("project_id","revision","run_id")
_MAX_CARDS=100
_ACTIVE={"QUEUED","RUNNING"}


def _rows(value):
    return [v for v in value if isinstance(v,dict)] if isinstance(value,list) else []


def _ids(value):
    if not isinstance(value,list):return set()
    return {v for v in value if isinstance(v,str) and 0<len(v)<=160}


def _matches(value, scope):
    return isinstance(value,dict) and all(value.get(k)==scope[k] for k in _SCOPE)


def _case_key(row):
    ident,version=row.get("case_id"),row.get("case_version")
    if isinstance(ident,str) and ident and type(version) is int and version>0:
        return ident,version
    return None


def _ref_key(value):
    return value if isinstance(value,str) and 0<len(value)<=160 else None


def _versions(value):
    if not isinstance(value,dict):return {}
    return {k:v for k,v in value.items() if _ref_key(k) and type(v) is int and v>0}


def _stable(scope,case,assertion,observation):
    return "problem_"+sha256(json.dumps([scope,case,assertion,observation],sort_keys=True,
                                             ensure_ascii=False,separators=(",",":")).encode()).hexdigest()[:32]


def _fact_ids(row):
    return _ids(row.get("evidence_ids"))


def _qualified_failure(run,case,assertion):
    # The ordinary and qualified owner ledgers are independently reprojected
    # by get_run. A recorded FAIL or a fact status by itself is not sufficient.
    for name in ("verdict_ledger","owner_operation_ledger"):
        ledger=run.get(name)
        if not isinstance(ledger,dict):continue
        for entry in _rows(ledger.get("entries")):
            if (_case_key(entry)==case and entry.get("assertion_id")==assertion and
                entry.get("assertion_status")=="FAIL" and entry.get("evidence_status")=="COMPLETE" and
                entry.get("execution_status")=="EXECUTED"):
                return True
    return False


def _safe_evidence(run,case):
    public={}
    for row in _rows(run.get("evidence")):
        eid=_ref_key(row.get("evidence_id"))
        if eid and row.get("case_id")==case[0] and row.get("available") is True:
            public[eid]={"evidence_id":eid,"kind":row.get("kind"),
                         "assertion_id":row.get("assertion_id"),"downloadable":True}
    owner=run.get("owner_operation_observations")
    if isinstance(owner,dict):
        for row in _rows(owner.get("observations")):
            eid=_ref_key(row.get("evidence_id"))
            if (eid and _case_key(row)==case and all(row.get(k)==run.get(k) for k in _SCOPE) and
                row.get("independently_verified") is True):
                public[eid]={"evidence_id":eid,"kind":row.get("source_kind"),"downloadable":False}
    return public


def _observed_comparison(scope,case,assertion,rule_digest,value):
    """Reproject an explicitly selected *measured behavior* comparison.

    No deployment binding, patch provenance, cause, or business certification
    is derived. This is deliberately separate from Agent01's verified
    isolated source-child comparison. Use existing compare_runs verification,
    plus exact assertion and version binding before exposing a transition.
    """
    if not isinstance(value,dict) or not assertion or not rule_digest:
        return None
    if (value.get("project_id")!=scope["project_id"] or value.get("baseline_run_id")!=scope["run_id"]
            or value.get("baseline_revision")!=scope["revision"] or
            not _ref_key(value.get("current_run_id")) or value["current_run_id"]==scope["run_id"]
            or not _ref_key(value.get("current_revision"))):
        return None
    rows=[r for r in _rows(value.get("cases")) if r.get("case_id")==case[0]]
    if len(rows)!=1:return None
    row=rows[0]
    if row.get("reason")!="SAME_RULE_WITH_VERIFIED_EVIDENCE" or row.get("classification") not in {
            "REGRESSION","FIXED","STILL_FAILING","UNCHANGED_PASS"}:return None
    left,right=row.get("baseline"),row.get("current")
    if not isinstance(left,dict) or not isinstance(right,dict):return None
    if (_case_key(left)!=case or _case_key(right)!=case or
            left.get("rule_digest")!=rule_digest or right.get("rule_digest")!=rule_digest or
            left.get("requirement_refs")!=right.get("requirement_refs")):return None
    a=[o for o in _rows(row.get("baseline_observations")) if o.get("assertion_id")==assertion]
    b=[o for o in _rows(row.get("current_observations")) if o.get("assertion_id")==assertion]
    if len(a)!=1 or len(b)!=1:return None
    a,b=a[0],b[0]
    if (_case_key(a)!=case or _case_key(b)!=case or a.get("run_id")!=scope["run_id"]
            or b.get("run_id")!=value["current_run_id"] or a.get("revision")!=scope["revision"]
            or b.get("revision")!=value["current_revision"] or a.get("kind")!=b.get("kind")
            or a.get("expected")!=b.get("expected") or a.get("status") not in {"PASS","FAIL"}
            or b.get("status") not in {"PASS","FAIL"}):
        return None
    return {"status":"VERIFIED_BEHAVIOR_COMPARISON","current_run_id":value["current_run_id"],
            "current_revision":value["current_revision"],"baseline_run_id":scope["run_id"],
            "baseline_revision":scope["revision"],"case_version":case[1],"assertion_id":assertion,
            "baseline_status":a["status"],"current_status":b["status"],
            "expected":redact(a.get("expected")),"baseline_actual":redact(a.get("actual")),
            "current_actual":redact(b.get("actual")),"patch_bound":False,
            "deployment_binding_verified":False,"root_cause_confirmed":False,
            "business_certification":False,
            "limitation":"只比较本项目两轮相同固定断言的实测结果；不证明运行部署来源、修改补丁、根因或完整业务签收。"}


def assemble_cards(run:dict, facts:dict, source:dict|None=None, impact:dict|None=None,
                   advice:dict|None=None, *, include_analysis:bool=False,comparison:dict|None=None,
                   component_errors:list[str]|None=None)->dict:
    """Pure scoped projection; does not accept client-supplied facts."""
    scope={k:run[k] for k in _SCOPE}
    errors=list(component_errors or [])
    if not _matches(facts,scope):
        facts={"problems":[],"observed_facts":[],"status":"UNKNOWN"}
        errors.append("运行事实作用域不一致，未生成问题卡。")
    for name,value in (("源码",source),("影响",impact),("分析",advice)):
        if value is not None and not _matches(value,scope):
            errors.append(name+"作用域不一致，未合并。")
            if name=="源码":source=None
            elif name=="影响":impact=None
            else:advice=None
    cases={_case_key(c):c for c in _rows(run.get("planned_cases"))+_rows(run.get("cases")) if _case_key(c)}
    source_rows=_rows((source or {}).get("source_refs"))
    impact_rows=_rows((impact or {}).get("impact_paths"))
    advice_rows=_rows((advice or {}).get("problems"))
    cards=[];seen=set()
    for raw in _rows(facts.get("problems")):
        case=_case_key(raw)
        assert_id=_ref_key(raw.get("assertion_id"))
        observation=_ref_key(raw.get("observation_id")) or _ref_key(raw.get("event_id")) or _ref_key(raw.get("problem_id"))
        if not case or case not in cases or not (assert_id or observation):
            continue
        if any(k in raw and raw.get(k)!=scope[k] for k in _SCOPE):
            continue
        card_id=_stable(scope,case,assert_id,observation)
        if card_id in seen:continue
        seen.add(card_id)
        permitted=_safe_evidence(run,case)
        requested=_fact_ids(raw)
        known=requested & permitted.keys()
        # Never rescue a card with a partial/fabricated proof by intersecting
        # the IDs and promoting the original mismatch to a confirmed defect.
        complete=bool(requested) and known==requested
        verified_fail=(raw.get("status")=="FAIL" and raw.get("verification_status")=="VERIFIED_FAILURE" and complete and
                       _qualified_failure(run,case,assert_id) and
                       (any(permitted[e].get("assertion_id")==assert_id for e in known) or
                        "owner_operation_manifest" in run))
        verified_observation=(complete and raw.get("verification_status")=="VERIFIED_OBSERVATION")
        group="CONFIRMED" if verified_fail else "OBSERVED" if verified_observation else "BLOCKED" if raw.get("status")=="BLOCKED" else "UNVERIFIED"
        if raw.get("status")=="FAIL" and not verified_fail:
            group="UNVERIFIED"
        limits=list(raw.get("limitations") or []) if isinstance(raw.get("limitations"),list) else []
        if not complete:limits.append("本问题引用的证据未完整核验，不接受为已证实缺陷。")
        if raw.get("status")=="FAIL" and not verified_fail:limits.append("未取得本用例、本断言的完整独立失败证据。")
        candidates=[]
        if complete:
            for row in source_rows:
                if row.get("project_id")!=scope["project_id"] or row.get("revision")!=scope["revision"]:continue
                ref_cases=_ids(row.get("case_ids"))
                if (case[0] not in ref_cases or not isinstance(row.get("case_ids"),list) or len(ref_cases)!=len(row["case_ids"])):continue
                ids=_ids(row.get("evidence_ids"))
                if not isinstance(row.get("evidence_ids"),list) or len(ids)!=len(row["evidence_ids"]):continue
                # One verified shared symbol can be linked to multiple failing
                # cases in this same run. Validate the *whole* source reference
                # against all of its pinned case evidence, then project only
                # the exact evidence intersection belonging to this card.
                # Never let a missing/foreign proof be rescued by intersection.
                ref_scope={}
                declared_cases={key[0] for key in cases if key[0] in ref_cases}
                if declared_cases!=ref_cases:continue
                for key in cases:
                    if key[0] in ref_cases:
                        for eid,proof in _safe_evidence(run,key).items():
                            if eid in ref_scope:
                                ref_scope[eid]=None
                            else:ref_scope[eid]=proof
                overlap=ids & known
                if not ids or not overlap or any(ref_scope.get(eid) is None for eid in ids):continue
                # Source refs are a case-scoped aggregate; output is an
                # assertion-scoped projection. Supplemental proofs are not
                # copied here or used to justify a suggestion for this card.
                if not _ref_key(row.get("ref_id")):continue
                candidates.append({k:row.get(k) for k in ("ref_id","path","symbol","start_line","end_line","snippet_hash",
                                  "reason","basis")}|{"evidence_ids":sorted(overlap),"candidate_only":True,
                                  "source_binding":(source or {}).get("source_binding","unverified")})
                if len(candidates)==3:break
        refs={row["ref_id"] for row in candidates}
        paths=[]
        for row in impact_rows:
            obj=row.get("changed_object")
            if not isinstance(obj,dict) or obj.get("ref_id") not in refs:continue
            if row.get("candidate_only") is not True:continue
            paths.append(row)
            if len(paths)>=25:break
        # Each concrete suggestion must be attributable to a source reference
        # in this card and to its independently verified evidence. Whole-run
        # suggestions or older versions remain in the analysis tab, not here.
        suggestions=[];retest={"status":"NOT_RUN"};inferences=[]
        for item in advice_rows:
            if _case_key(item)!=case:continue
            if cases[case].get("rule_digest") and item.get("rule_digest")!=cases[case].get("rule_digest"):continue
            for suggestion in _rows(item.get("suggestions")):
                if (suggestion.get("source_ref_id") in refs and
                    _ids(suggestion.get("evidence_ids")) and
                    _ids(suggestion.get("evidence_ids"))<=known):
                    suggestions.append(suggestion)
            for inference in _rows(item.get("inferences")):
                if _ids(inference.get("evidence_ids")) and _ids(inference.get("evidence_ids"))<=known:
                    inferences.append(inference)
            # Retest belongs to a case and an explicitly selected run. Don't
            # claim a particular patch fixed an assertion whose advice is not
            # joined here. The explicit comparison is retained as advisory.
            if complete and isinstance(item.get("retest"),dict):
                retest={**item["retest"],"case_comparison_only":not bool(suggestions)}
        precise={};expanded={}
        conflicts=set()
        for path in paths:
            target=precise if path.get("regression_scope")=="precise_static" else expanded
            for ident,version in _versions(path.get("regression_case_versions")).items():
                if ident in precise and precise[ident]!=version or ident in expanded and expanded[ident]!=version:
                    conflicts.add(ident);continue
                target[ident]=version
        for ident in conflicts:precise.pop(ident,None);expanded.pop(ident,None)
        for ident in precise:expanded.pop(ident,None)
        if conflicts:limits.append("回归候选版本有冲突，已排除，需重新选择固定版本。")
        # No fabricated patch or implicit success. Compact first screen with
        # source diagnostics, evidence IDs and optional advice in detail.
        title=cases[case].get("title") or case[0]
        cards.append({"problem_id":card_id,**scope,"case_id":case[0],"case_version":case[1],
                      "assertion_id":assert_id,"observation_id":observation,"title":redact(title),
                      "status_group":group,"status":"FAIL" if verified_fail else raw.get("status") if raw.get("status")!="FAIL" else "UNKNOWN",
                      "verification_status":raw.get("verification_status"),"recorded_status":raw.get("recorded_status"),
                      "expected":redact(raw.get("expected")) if complete else None,
                      "actual":redact(raw.get("actual")) if complete else None,
                      "difference":redact(raw.get("difference")) if complete else None,
                      "steps":redact(raw.get("steps",raw.get("reproduction_steps",raw.get("actions",[])))) if complete else [],
                      "observed_facts":redact(raw.get("observed_facts",raw.get("facts",[]))) if complete else [],
                      "evidence":[permitted[eid] for eid in sorted(known)],
                      "source_candidates":redact(candidates),"impact_paths":redact(paths),
                      "unverified_dimensions":redact((impact or {}).get("unverified_dimensions",[])),
                      "inferences":redact(inferences),"suggestions":redact(suggestions),
                      "regression":{"precise_case_versions":precise,"expanded_case_versions":expanded,
                                    "auto_execute":False},
                      "retest":redact(retest),"observed_comparison":_observed_comparison(scope,case,assert_id,cases[case].get("rule_digest"),comparison) if complete else None,"limitations":redact(limits),
                      "auto_apply":False,"runtime_root_cause_confirmed":False})
        if len(cards)>=_MAX_CARDS:
            errors.append("问题卡达到显示上限；其余结果请查看本轮完整报告。")
            break
    counts={key:sum(c["status_group"]==key for c in cards) for key in ("CONFIRMED","OBSERVED","BLOCKED","UNVERIFIED")}
    return {"schema":_SCHEMA,**scope,"run_status":run.get("status"),"status":facts.get("status","UNKNOWN"),
            "analysis_loaded":include_analysis,"cards":cards,"counts":counts,
            "limitations":redact(errors+([] if not isinstance(facts.get("limitations"),list) else facts["limitations"])),
            "model_calls":0,"auto_apply":False}


@router.get("/runs/{run_id}/problem-cards")
def problem_cards(run_id:str,include_analysis:bool=True,retest_run_id:str|None=None):
    from .v2_runs import get_run
    from .runtime_events import build_problem_facts
    run=get_run(run_id)
    if retest_run_id is not None and (not _ref_key(retest_run_id) or retest_run_id==run_id):
        error(422,"INVALID_PROBLEM_RETEST","请选择不同的固定运行作为复测对照。")
    scope={k:run[k] for k in _SCOPE}
    if run.get("status") in _ACTIVE:
        return assemble_cards(run,{**scope,"problems":[],"status":"RUNNING"},
                              include_analysis=False)
    try:
        facts=build_problem_facts(run_id)
    except (ValueError,TypeError,KeyError,OSError):
        facts={**scope,"problems":[],"status":"UNKNOWN","limitations":["本轮运行证据当前无法重新核验。"]}
    source=impact=advice=comparison=None;errors=[]
    if include_analysis and _rows(facts.get("problems")):
        from .v2_source import analyze_run,get_impact
        from .problem_advice import problem_advice_for_run
        for i,(name,call) in enumerate((("源码",lambda:analyze_run(run_id)),
                                       ("影响",lambda:get_impact(run_id)),
                                       ("分析",lambda:problem_advice_for_run(run_id,retest_run_id=retest_run_id)))):
            try:value=call()
            except Exception:
                errors.append(name+"当前无法核验，未生成对应结论。");continue
            if i==0:source=value
            elif i==1:impact=value
            else:advice=value
    if include_analysis and retest_run_id is not None:
        from .v2_runs import compare_runs
        try:comparison=compare_runs(retest_run_id,run_id)
        except Exception:errors.append("所选复测无法按同项目固定用例比较，未接受行为变化结论。")
    return assemble_cards(run,facts,source,impact,advice,include_analysis=include_analysis,comparison=comparison,component_errors=errors)
