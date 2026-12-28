"""Read-only problem navigation from a single pinned run.

No model settings or provider dispatch are needed. A candidate is never a
confirmed root cause and a saved model suggestion is not an applied patch.
"""
from __future__ import annotations

from collections import Counter
from contextlib import closing
import json
import sqlite3

from fastapi import APIRouter, HTTPException

from . import dispatch_receipts as receipts, local_analysis as la, v2_analysis as analysis
from . import v2_cases, v2_projects, v2_runs, v2_source
from .model_gateway import GatewayError
from .v2_common import data_dir, error

router = APIRouter()
SCHEMA = "ProblemAdvice/v1"
_READ_ERRORS = (HTTPException, OSError, ValueError, TypeError, KeyError, sqlite3.Error, GatewayError)
_SCOPE = ("run_id", "project_id", "revision")


def _rows(value):
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _id_list(value):
    if not isinstance(value, list) or any(not isinstance(v, str) or not v for v in value):
        return []
    return value if len(set(value)) == len(value) else []


def _unique(rows, key):
    counts = Counter(row.get(key) for row in rows if isinstance(row.get(key), str))
    return {row[key]: row for row in rows if isinstance(row.get(key), str) and counts[row[key]] == 1}


def _scope_matches(row, scope, keys=_SCOPE):
    return all(row.get(key) == scope.get(key) for key in keys)


def _approved_pins(run):
    """Never refresh to latest case versions or substitute a different project."""
    pinned = {}
    for cid, pin in _unique(_rows(run.get("planned_cases")), "case_id").items():
        v = pin.get("case_version")
        if type(v) is not int or v < 1:
            continue
        try:
            case = v2_cases.get_case(cid, v)
        except _READ_ERRORS:
            continue
        if (case.get("project_id"), case.get("case_id"), case.get("case_version"), case.get("rule_digest"),
                case.get("review_state")) != (run["project_id"], cid, v, pin.get("rule_digest"), "approved"):
            continue
        if not isinstance(pin.get("rule_digest"), str) or not pin["rule_digest"]:
            continue
        pinned[cid] = case
    return pinned


def _ledger_assertions(run, case):
    ledger = run.get("verdict_ledger") or {}
    if not _scope_matches(ledger, run) or ledger.get("status") != "PROJECTED":
        return {}
    return _unique([entry for entry in _rows(ledger.get("entries"))
                    if _scope_matches(entry, run) and all(entry.get(k) == case.get(k)
                    for k in ("case_id", "case_version", "rule_digest"))], "assertion_id")


def _confirmed_assertion(entry, obs, run):
    if (entry.get("execution_status"), entry.get("evidence_status"), entry.get("assertion_status")) != (
            "EXECUTED", "COMPLETE", obs.get("status")):
        return False
    refs = {r.get("evidence_id") for r in _rows(entry.get("observation_refs"))
            if _scope_matches(r, run) and r.get("case_id") == obs.get("case_id")
            and r.get("case_version") == obs.get("case_version") and r.get("assertion_id") == obs.get("assertion_id")}
    return bool(obs.get("evidence_ids")) and set(obs["evidence_ids"]) <= refs


def _failure_rows(run, pins, manifest):
    # Use the same immutable failure/byte recheck as source attribution. It
    # independently validates the note, screenshot, case, and assertion.
    try:
        verified, _ = v2_source._verified_failures(run, list(pins.values()), (manifest.get("service") or {}).get("path_prefix", "/"))
    except _READ_ERRORS:
        return {}
    by_case = {}
    ledgers = {cid: _ledger_assertions(run, case) for cid, case in pins.items()}
    for obs in _rows(run.get("observations")):
        cid, aid = obs.get("case_id"), obs.get("assertion_id")
        if (cid, aid) not in verified or obs.get("status") != "FAIL" or cid not in pins:
            continue
        row = {key: obs.get(key) for key in ("step_id", "assertion_id", "kind", "expected", "actual", "status")}
        row["evidence_ids"] = _id_list(obs.get("evidence_ids"))
        if not row["evidence_ids"]:
            continue
        row["confirmed"] = _confirmed_assertion(ledgers[cid].get(aid, {}), obs, run)
        by_case.setdefault(cid, []).append(row)
    return by_case


def _history(run):
    """Only same-scope completed records with a server validation receipt.

    No request/control secrets, raw model responses, settings, table
    initialization, lease expiry, cache reuse or dispatch side effects.
    Legacy history remains in the ordinary history UI, not promoted here.
    """
    path = data_dir() / "upgrade.sqlite3"
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True, timeout=10)) as db:
        db.row_factory = sqlite3.Row
        if not receipts.has_table(db):
            return []
        jobs = []
        for table in ("v2_analysis_jobs", "v2_agent_analysis_jobs"):
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is None:
                continue
            # Table names are internal constants. Never select capability or
            # request payload columns (private operator handoff data).
            for saved in db.execute(f"""SELECT job_id,project_id,revision,run_id,case_id,task,status,input_digest,
                       output_json,created_at FROM {table}
                       WHERE run_id=? AND project_id=? AND revision=? AND status='complete'
                       AND task IN ('T3','T4') ORDER BY created_at DESC,job_id DESC LIMIT 100""",
                       (run["run_id"], run["project_id"], run["revision"])):
                row = dict(saved)
                try:
                    proof = receipts.summary(db, row["job_id"])
                    if (not proof or proof.get("validation_status") != "VERIFIED"
                            or "validated" not in proof.get("events", [])
                            or not proof.get("response_digest")
                            or not _scope_matches(proof, row, _SCOPE + ("job_id", "task", "case_id", "input_digest"))):
                        continue
                    row["output"] = json.loads(row.pop("output_json") or "{}")
                    if isinstance(row["output"], dict):
                        row["provider"] = proof["provider"]
                        jobs.append(row)
                except _READ_ERRORS:
                    continue
        return sorted(jobs, key=lambda j: (j["created_at"],j["job_id"]), reverse=True)


def _source_context(run):
    try:
        result = v2_source.analyze_run(run["run_id"])
        if _scope_matches(result, run):
            return result
    except _READ_ERRORS:
        pass
    return {"source_binding":"unverified", "source_refs":[], "limitations":["源码候选当前不可核验。"]}


def _candidates(run, cid, evidence, source):
    out = []
    scope = _unique(_rows(source.get("source_refs")), "ref_id")
    for ref_id, row in scope.items():
        ids = _id_list(row.get("evidence_ids"))
        # A run-level edge or a candidate for another case is insufficient.
        if (not _scope_matches(row,run,("project_id","revision")) or cid not in _id_list(row.get("case_ids"))
                or not ids or not set(ids) & evidence):
            continue
        try:
            detail = v2_source.get_source_detail(run["run_id"], ref_id)
            if any(detail.get(k) != row.get(k) for k in ("ref_id", "project_id", "revision", "path", "symbol", "start_line",
                                                       "end_line", "snippet_hash")):
                continue
            if v2_source.digest(detail["snippet"])!=row["snippet_hash"]:
                continue
            snippet = la.safe_snippet(row["path"], detail["snippet"], max_chars=800)
            # Even an unverified deployment may expose a pinned static
            # *candidate*, never a code attribution or proposed replacement.
            x = {key: row.get(key) for key in ("path","symbol","start_line","end_line","snippet_hash","basis","reason")}
            x.update(source_ref_id=ref_id, revision=run["revision"], snippet=snippet, candidate_only=True,
                     reason=la.redacted(str(row.get("reason","")),400),
                     evidence_ids=sorted(set(ids)&evidence), source_binding=source.get("source_binding","unverified"))
            out.append(x)
        except _READ_ERRORS:
            continue
        if len(out) == 3:
            break
    return out


def _related(run, cid, pins, candidates, source):
    related = {cid: "original_failure"}
    allowed_refs = {c["source_ref_id"] for c in candidates}
    for item in _rows(source.get("impact_candidates")):
        if (not _scope_matches(item,run) or item.get("symbol_id") not in allowed_refs
                or item.get("candidate_only") is not True):
            continue
        for field, basis in (("retest_case_versions", "precise_association"),
                             ("expanded_or_ambiguous_case_versions", "expanded_or_ambiguous")):
            versions = item.get(field)
            if not isinstance(versions, dict):
                continue
            for other, v in versions.items():
                if other in pins and type(v) is int and pins[other]["case_version"] == v:
                    if related.get(other) not in ("original_failure", "precise_association"):
                        related[other] = basis
    return [{"case_id":other, "case_version":pins[other]["case_version"], "rule_digest":pins[other]["rule_digest"],
             "title":la.redacted(str(pins[other].get("title","")),180), "basis":basis} for other,basis in related.items()]


def _model_advice(run, cid, observations, candidates, related, history):
    """Recheck complete stored advice against the live narrow reference set.
    The latest accepted job per task is used; never revive an older response
    just to obtain a patch. Model facts are deliberately not consumed.
    """
    by_ref = {c["source_ref_id"]:c for c in candidates if c.get("source_binding")=="verified"}
    if not by_ref:
        return [], []
    eid_set = {eid for obs in observations for eid in obs["evidence_ids"]}
    related_ids = {r["case_id"] for r in related}
    inferred, proposals = [], []
    tasks = set()
    for job in history:
        task = job.get("task")
        if task in tasks or job.get("case_id") != cid or not _scope_matches(job,run):
            continue
        tasks.add(task)
        result = job["output"]
        # Re-run the existing strict validator. Stored T3 program-only facts
        # may have a larger cardinality than model facts: intentionally discard
        # those facts; they are generated separately from current evidence.
        data = {"evidence":[{"id":eid} for eid in sorted(eid_set)],
                "source_refs":[{"ref_id":ref,"snippet":row["snippet"]} for ref,row in by_ref.items()],
                "related_cases":[{"case_id":r} for r in sorted(related_ids)]}
        data["candidates"]=data["source_refs"]
        try:
            if task == "T3":
                safe=la.validate_output("T3",data,la.canonical(
                    {"facts":[],"hypotheses":result.get("hypotheses",[]),"limitations":[]}))
                for h in safe["hypotheses"]:
                    refs = h["source_ref_ids"]
                    if refs and not all(set(h["evidence_ids"]) & set(by_ref[r]["evidence_ids"]) for r in refs):
                        continue
                    inferred.append({**h,"kind":"VALIDATED_MODEL_HYPOTHESIS","job_id":job["job_id"],
                                     "root_cause_verified":False})
            elif task=="T4":
                safe=la.validate_output("T4", data, la.canonical(
                    {"suggestions":result.get("suggestions",[]),"limitations":[]}))
                for s in safe["suggestions"]:
                    if not set(s["evidence_ids"]) & set(by_ref[s["source_ref_id"]]["evidence_ids"]):
                        continue
                    proposals.append({**s,"kind":"VALIDATED_MODEL_ADVICE","job_id":job["job_id"],
                                      "applied":False,"root_cause_verified":False})
        except _READ_ERRORS:
            continue
    return inferred, proposals


def _navigation(case, observations, candidates, related):
    """Evidence-limited deterministic guidance, not a patch generator."""
    evidence = sorted({eid for obs in observations for eid in obs["evidence_ids"]})
    witnesses = analysis._numeric_witnesses(analysis._confirmed_rule(case), observations)
    choices = []
    for witness in witnesses:
        ambiguous = witness.get("ambiguous") is True
        choices.append({"kind":"NUMERIC_CORRESPONDENCE", "cause":
            f"独立数值对应：{witness['observed_expression']} 与实际吻合；{witness['expected_expression']} 与预期吻合。"
            + (" 存在多解。" if ambiguous else " 仅为待核对的计算关系。"),
            "verify":"核对输入变量含义，并用能区分表达式的独立输入复测。",
            "evidence_ids":witness["evidence_ids"],"source_ref_ids":[],"root_cause_verified":False})
    suggestions = []
    for candidate in candidates:
        if candidate["source_binding"] != "verified" or candidate["snippet"] is None:
            continue
        kinds = {obs["kind"] for obs in observations
                 if set(obs["evidence_ids"]) & set(candidate["evidence_ids"])}
        if not kinds:
            continue
        if "persisted_text" in kinds:
            focus="先核对候选处保存动作与刷新后的读取路径；区分提交、持久化、缓存与重新渲染，再只改已证实错误的环节。"
        elif "money_cents" in kinds or "row_count" in kinds:
            focus="核对候选处计算或筛选的输入、条件与已批准预期，只修改复测证实的错误项。"
        elif any(k.startswith("api_") for k in kinds if isinstance(k,str)):
            focus="核对候选接口的参数、分支与返回值，并区分客户端请求和服务端实际执行。"
        else:
            focus="对照失败步骤和独立预期，检查候选处输入、事件处理及输出状态，只修改已复现且定位的错误。"
        suggestions.append({"kind":"DETERMINISTIC_REVIEW","source_ref_id":candidate["source_ref_id"],"job_id":None,
                            "change":focus,"before":None,"after":None,"applied":False,"root_cause_verified":False,
                            "evidence_ids":candidate["evidence_ids"],"side_effects":["可能影响共享调用方、异常及正常路径；先复测原失败、关联和无关控制。"],
                            "retest_case_ids":[r["case_id"] for r in related]})
    if not suggestions:
        suggestions.append({"kind":"DETERMINISTIC_REVIEW","source_ref_id":None,"job_id":None,
            "change":"当前无法核实代码修改位置。先在隔离环境复现，并确认独立预期、实际输入和运行目标版本。",
            "before":None,"after":None,"applied":False,"root_cause_verified":False,"evidence_ids":evidence,
            "side_effects":["暂无可安全执行的代码建议。"],"retest_case_ids":[r["case_id"] for r in related]})
    return choices, suggestions


def _not_run():
    return {"status":"NOT_RUN","run_id":None,"revision":None,"patch_bound":False,
            "semantic_correctness_verified":False,"case_results":[],
            "limitations":["没有绑定到此问题和隔离副本的真实复测结果；建议并非已执行或已修复。"]}


def _owner_cards(run, pins, requested=None):
    """Consume the independent owner-proof projection, never masquerade
    private owner receipts as ordinary evidence files or source anchors."""
    try:
        from .runtime_events import build_problem_facts
        projection=build_problem_facts(run["run_id"])
    except (ImportError, *_READ_ERRORS):
        return []
    if (projection.get("schema")!="shipready.problem-facts/v1" or not _scope_matches(projection,run)):
        return []
    ledger=run.get("owner_operation_ledger") or {}
    if (not _scope_matches(ledger,run) or ledger.get("status")!="FAIL" or ledger.get("evidence_status")!="COMPLETE"):
        return []
    cards=[]
    for row in _rows(projection.get("problems")):
        cid=row.get("case_id")
        case=pins.get(cid)
        if (not case or (requested is not None and cid!=requested) or not _scope_matches(row,run)
                or row.get("case_version")!=case["case_version"] or ledger.get("case_id")!=cid
                or ledger.get("case_version")!=case["case_version"]
                or row.get("kind")!="OWNER_OPERATION_INVARIANT" or row.get("status")!="FAIL"
                or row.get("verification_status")!="VERIFIED_FAILURE" or row.get("independent_readback") is not True):
            continue
        proof=[{k:r[k] for k in ("evidence_id","evidence_digest","kind")} for r in _rows(row.get("evidence_refs"))
               if r.get("kind")=="private_owner_receipt" and isinstance(r.get("evidence_id"),str)
               and isinstance(r.get("evidence_digest"),str) and receipts.HEX.fullmatch(r["evidence_digest"])]
        if not proof or set(_id_list(row.get("evidence_ids"))) != {r["evidence_id"] for r in proof}:
            continue
        def shown(value):
            return la.redacted(la.canonical(value),200)
        facts=[{"text":"独立业主操作核验：预期="+shown(row.get("expected"))+"；实际="+shown(row.get("actual")),
                "evidence_ids":[],"owner_receipt_refs":proof}]
        related=[{"case_id":cid,"case_version":case["case_version"],"rule_digest":case["rule_digest"],
                  "title":la.redacted(str(case.get("title","")),180),"basis":"original_failure"}]
        cards.append({"case_id":cid,"case_version":case["case_version"],"rule_digest":case["rule_digest"],
            "title":related[0]["title"],"status":"VERIFIED_FAILURE","business_failure_verified":True,
            "facts":facts,"owner_receipt_refs":proof,"candidates":[],"inferences":[],"related_cases":related,
            "suggestions":[{"kind":"DETERMINISTIC_REVIEW","source_ref_id":None,"job_id":None,
               "change":"先复现同一经批准的操作，沿客户端动作、独立读取与详情核验检查首次状态偏差，再定位最小修改。",
               "before":None,"after":None,"applied":False,"root_cause_verified":False,"evidence_ids":[],
               "side_effects":["目前没有与此业主操作固定运行绑定的源码归因。"],"retest_case_ids":[cid]}],
            "unknowns":["业主操作凭据独立于普通截图、源码和模型派发；尚未证实代码根因或隔离修复完成。"],
            "retest":_not_run()})
    return cards


def _retake(run, manifest, retest_run_id):
    """Explicit isolated static child snapshot only. No arbitrary service
    deployment is treated as a verified revision or an isolated copy."""
    other=v2_runs.get_run(retest_run_id)
    if (other.get("run_id")!=retest_run_id or other.get("project_id")!=run["project_id"]):
        error(404,"PROBLEM_RETEST_SCOPE_MISMATCH","复测运行不属于该项目。")
    if retest_run_id==run["run_id"]:
        error(422,"PROBLEM_RETEST_SAME_RUN","原运行不能作为自己的复测结果。")
    child=v2_projects.get_revision(run["project_id"],other["revision"])
    if child.get("parent_revision")!=run["revision"]:
        error(409,"PROBLEM_RETEST_REVISION_MISMATCH","复测必须显式选择原版本的直接子快照。")
    if (manifest.get("mode")!="static" or child.get("mode")!="static"
            or run.get("source_binding")!="verified" or other.get("source_binding")!="verified"
            or not run.get("finished_at") or not other.get("finished_at")
            or other.get("created_at","") < run["finished_at"]
            or other.get("status") not in {"PASS","FAIL","PARTIAL"}
            or v2_source._historical_build_binding(run,manifest).get("static_snapshot_binding_verified") is not True
            or v2_source._historical_build_binding(other,child).get("static_snapshot_binding_verified") is not True):
        return other, child, None
    # Verify every file in both immutable snapshots, not merely metadata.
    v2_projects.snapshot_root(run["project_id"],run["revision"])
    v2_projects.snapshot_root(run["project_id"],other["revision"])
    return other,child,v2_runs.compare_runs(other["run_id"],run["run_id"])


def _is_exact_patch(run, other, problem):
    """Prove only byte identity of a single proposed substitution. Does not
    apply the patch, prove causality, or approve the changed code."""
    diff=v2_projects.diff_revisions(run["project_id"],run["revision"],other["revision"])
    if diff.get("added") or diff.get("deleted") or len(diff.get("changed",[]))!=1:
        return None
    candidates={c["source_ref_id"]:c for c in problem["candidates"]}
    for proposal in problem["suggestions"]:
        ref=candidates.get(proposal["source_ref_id"])
        before,after=proposal["before"],proposal["after"]
        if (proposal["kind"]!="VALIDATED_MODEL_ADVICE" or not ref or not before or after is None
                or ref["path"]!=diff["changed"][0]):
            continue
        left=v2_projects.read_snapshot_file(run["project_id"],run["revision"],ref["path"])
        right=v2_projects.read_snapshot_file(run["project_id"],other["revision"],ref["path"])
        orig,new=before.encode("utf-8"),after.encode("utf-8")
        if left.count(orig)==1 and left.replace(orig,new,1)==right:
            return {"job_id":proposal["job_id"],"source_ref_id":ref["source_ref_id"],
                    "path":ref["path"],"snippet_hash":ref["snippet_hash"]}
    return None


def _retest_view(run, other, comparison, problem):
    out=_not_run()
    out.update(run_id=other["run_id"],revision=other["revision"])
    out["status"]="UNVERIFIED"
    out["limitations"]=["所选复测未能核验为同一固定目标的隔离静态子快照，或比较证据不完整。"]
    if comparison is None or comparison.get("status")=="INCOMPARABLE":
        return out
    related={r["case_id"] for r in problem["related_cases"]}
    for row in comparison.get("cases",[]):
        cid=row["case_id"]
        a,b=row.get("baseline"),row.get("current")
        purpose="original_failure" if cid==problem["case_id"] else "related" if cid in related else "other_control"
        entry={"case_id":cid,"purpose":purpose,"classification":"INCOMPARABLE","baseline_status":None,
               "current_status":None,"baseline_evidence_ids":[],"current_evidence_ids":[],
               "independent_rule_reverified":False}
        if (a and b and row.get("classification")!="INCOMPARABLE" and a.get("case_version")==b.get("case_version")
                and a.get("rule_digest")==b.get("rule_digest") and a.get("rule_digest")):
            entry.update(classification="FAIL_TO_PASS" if row["classification"]=="FIXED" else row["classification"], baseline_status=a["status"],current_status=b["status"],
                case_version=a["case_version"],rule_digest=a["rule_digest"])
            ledgers=[_ledger_assertions(r,c) for r,c in ((run,a),(other,b))]
            both=True
            for current,observations,ledger,key in ((run,row["baseline_observations"],ledgers[0],"baseline_evidence_ids"),
                    (other,row["current_observations"],ledgers[1],"current_evidence_ids")):
                entry[key]=sorted({eid for obs in observations for eid in obs.get("evidence_ids",[])})
                both=both and bool(observations) and all(_confirmed_assertion(ledger.get(o.get("assertion_id"),{}),o,current) for o in observations)
            entry["independent_rule_reverified"]=both
        out["case_results"].append(entry)
    primary=next((r for r in out["case_results"] if r["purpose"]=="original_failure"),None)
    if not primary or primary["baseline_status"]!="FAIL" or not primary["current_status"]:
        return out
    patch=_is_exact_patch(run,other,problem)
    out.update(status="VERIFIED_ISOLATED_COMPARISON",patch_bound=bool(patch),
               patch_reference=patch,semantic_correctness_verified=False)
    out["limitations"]=[
        "仅比较两轮实际观察及相同固定用例；不是整项目通过，也不证明根因。",
        "复测快照与所保存建议的单一字节替换一致。" if patch else "仅有真实版本对照，未核验与某条修改建议严格一致的单一补丁。",
        "缺失用例、规则未完整复核和不可比较项单列，不算通过。"]
    return out


def problem_advice_for_run(run_id: str, *, project_id: str | None=None, revision: str | None=None,
                           case_id: str | None=None, retest_run_id: str | None=None) -> dict:
    """Local, advisory-only view; never starts a run, model or code write."""
    run = v2_runs.get_run(run_id)
    if (run.get("run_id") != run_id or (project_id is not None and run.get("project_id") != project_id)
            or (revision is not None and run.get("revision") != revision)):
        error(404,"PROBLEM_ADVICE_SCOPE_MISMATCH","运行不属于所选项目或版本。")
    out = {"schema":SCHEMA, **{k:run[k] for k in _SCOPE},"model_calls":0,"advisory_only":True,"auto_apply":False,
           "problems":[],"limitations":[]}
    if run.get("status") not in {"PASS","FAIL","PARTIAL","BLOCKED","UNVERIFIED"}:
        out["limitations"].append("运行未完成或已取消，不生成问题建议。")
        return out
    pins = _approved_pins(run)
    if case_id is not None and case_id not in pins:
        error(404,"PROBLEM_ADVICE_CASE_MISMATCH","用例未与该运行的批准版本唯一绑定。")
    manifest = v2_projects.get_revision(run["project_id"],run["revision"])
    if run.get("owner_operation_manifest") is not None:
        out["problems"]=_owner_cards(run,pins,case_id)
        if not out["problems"]:
            out["limitations"].append("业主操作没有当前可独立复核的失败凭据；不生成根因、补丁或业务失败。")
        if retest_run_id is not None:
            out["limitations"].append("业主目标复测当前需要独立授权及验证；所选普通比较不证明真实部署和修复。")
        return out
    retake=_retake(run,manifest,retest_run_id) if retest_run_id is not None else None
    failures = _failure_rows(run,pins,manifest)
    if not failures:
        out["limitations"].append("未找到与批准用例、当前证据及运行绑定的失败观察。未测试或受阻不等于功能通过。")
        return out
    source = _source_context(run)
    try:
        history = _history(run)
    except _READ_ERRORS:
        history=[]
        out["limitations"].append("历史模型建议当前不可核验；仅显示确定性导航。")
    for cid, observations in failures.items():
        if case_id is not None and cid!=case_id:
            continue
        case=pins[cid]
        evidence={eid for row in observations for eid in row["evidence_ids"]}
        candidates=_candidates(run,cid,evidence,source)
        related=_related(run,cid,pins,candidates,source)
        facts=analysis._program_facts({"observations":observations,"evidence":[{"id":eid} for eid in sorted(evidence)]})
        confirmed = all(o["confirmed"] for o in observations)
        inferences,suggestions=_navigation(case,observations,candidates,related)
        model_inferences, model_suggestions = _model_advice(run,cid,observations,candidates,related,history)
        unknowns=["目前未证实实际代码根因，也未证明修复效果。"]
        if not confirmed:
            unknowns.append("存在仅核验到的客户端失败观察，缺少完整独立验收账本；不宣称业务规则违规。")
        if source.get("source_binding")!="verified":
            unknowns.append("运行部署与固定源码快照的绑定未核验；仅保留静态排查位置，禁止代码级修改建议。")
        if not candidates:
            unknowns.append("没有与该用例、失败证据及版本绑定的可核验源码候选。")
        out["problems"].append({"case_id":cid,"case_version":case["case_version"],"rule_digest":case["rule_digest"],
            "title":la.redacted(str(case.get("title","")),180),"status":"VERIFIED_FAILURE" if confirmed else "OBSERVED_ONLY",
            "business_failure_verified":confirmed,"facts":facts,"candidates":candidates,
            "inferences":inferences+model_inferences,"suggestions":model_suggestions+suggestions,
            "unknowns":unknowns,"related_cases":related,"retest":_not_run()})
        if retake:
            other,_,comparison=retake
            try:
                out["problems"][-1]["retest"]=_retest_view(run,other,comparison,out["problems"][-1])
            except _READ_ERRORS:
                out["problems"][-1]["retest"]={**_not_run(),"status":"UNVERIFIED","run_id":other["run_id"],
                    "revision":other["revision"],"limitations":["当前无法完整复核所选复测证据和固定快照。"]}
    return out


@router.get("/runs/{run_id}/problem-advice")
def problem_advice_route(run_id:str,project_id:str|None=None,revision:str|None=None,case_id:str|None=None,retest_run_id:str|None=None):
    return problem_advice_for_run(run_id,project_id=project_id,revision=revision,case_id=case_id,retest_run_id=retest_run_id)
