"""V6.1 local, bounded whole-project analysis summary.

Compose the existing independently verified snapshot inventory and finite source
review. No imported code, model, service, screenshot, or business verdict is
executed or generated. Review priority is not defect severity or test coverage.
"""
from __future__ import annotations

from collections import defaultdict
from pathlib import PurePosixPath
import re
from typing import Any

from fastapi import APIRouter, Request

from .v2_common import error
from .v2_projects import _reject_query, get_revision
from .v2_project_profile import get_project_profile
from .v6_feature_tree import get_feature_tree
from .v6_source_review import review_source

router = APIRouter(prefix="/api/v6")
SCHEMA = "shipready.project-analysis.v1"

# These are presentation limits, not sampling claims. The underlying static
# index and semantic review have separate budgets and their omissions survive.
MAX_MODULES = 120
MAX_FUNCTIONS = 600
MAX_FEATURES = 300
MAX_FUNCTIONS_PER_MODULE = 80
MAX_FEATURES_PER_MODULE = 48
MAX_DOUBTS = 30
MAX_OMITTED_PATHS = 100
MAX_RELATIONS = 12
MAX_VERIFY = 8

_SHA = re.compile(r"[0-9a-f]{64}\Z")
_SENSITIVE = re.compile(r"password|secret|token|cookie|authorization|api_?key|private_?key|credential", re.I)
_SYMBOL = re.compile(r"[\w$<>.]+\Z", re.UNICODE)
_PRIORITY = {"HIGH": 0, "MEDIUM": 1, "NORMAL": 2, "UNKNOWN": 3}
_REF_FIELDS = ("ref_id", "path", "symbol", "start_line", "end_line", "snippet_hash", "source_file_sha256")


def _text(value: Any, limit: int = 500) -> str | None:
    if not isinstance(value, str) or not value.strip() or _SENSITIVE.search(value):
        return None
    if any(ord(c) < 32 and c not in "\t\n\r" for c in value):
        return None
    # Prevent automatic summaries from displaying raw multiline source excerpts.
    return " ".join(value.split())[:limit]


def _scope(obj: dict, meta: dict, *, all_scope: bool = False) -> None:
    if (obj.get("project_id"), obj.get("revision"), obj.get("content_digest")) != (
            meta["project_id"], meta["revision"], meta["content_digest"]) or (
            all_scope and obj.get("scope") != "all"):
        error(409, "PROJECT_ANALYSIS_SCOPE_MISMATCH", "分析结果与固定快照范围或摘要不一致；请重新选择版本。")


def _ref(row: Any, meta: dict, manifest: dict[str, str]) -> dict | None:
    if not isinstance(row, dict):
        return None
    if (row.get("project_id"), row.get("revision")) != (meta["project_id"], meta["revision"]):
        return None
    path, symbol = row.get("path"), row.get("symbol")
    if not isinstance(path, str) or path not in manifest or _SENSITIVE.search(path):
        return None
    if not isinstance(symbol, str) or len(symbol) > 160 or not _SYMBOL.fullmatch(symbol) or _SENSITIVE.search(symbol):
        return None
    start, end = row.get("start_line"), row.get("end_line")
    if type(start) is not int or type(end) is not int or not 1 <= start <= end:
        return None
    if not isinstance(row.get("ref_id"), str) or not 1 <= len(row["ref_id"]) <= 160:
        return None
    if not isinstance(row.get("snippet_hash"), str) or not _SHA.fullmatch(row["snippet_hash"]):
        return None
    if row.get("source_file_sha256") != manifest[path] or not _SHA.fullmatch(manifest[path]):
        return None
    return {key: row[key] for key in _REF_FIELDS}


def _integer(row: dict, key: str) -> int:
    v = row.get(key)
    return v if type(v) is int and v >= 0 else 0


def _profile(meta: dict, profile: dict) -> dict:
    def strings(key):
        return [v for value in profile.get(key, [])[:30] if (v := _text(value, 80))]
    stacks, layers = strings("stacks"), strings("layers")
    mode = meta.get("mode")
    readiness = profile.get("setup", {}).get("readiness", "UNKNOWN")
    if "frontend" in layers and "backend" in layers:
        label = "前后端工程（静态识别候选）"
    elif "frontend" in layers:
        label = "Web 前端工程（静态识别候选）"
    elif "backend" in layers:
        label = "后端 / API 工程（静态识别候选）"
    elif mode in {"service", "combined"}:
        label = "已登记服务目标，运行状态未探测"
    elif stacks:
        label = "源码工程（按已识别语言拆解）"
    else:
        label = "仅文件清单或未识别工程，能力待确认"
    return {"label": label, "mode": mode, "can_run": meta.get("can_run") is True,
            "source_binding": meta.get("source_binding"), "stacks": stacks, "layers": layers,
            "readiness": readiness, "profile_status": profile.get("status"),
            "counts": {key: len(profile.get(key, [])) for key in
                       ("pages", "api_endpoints", "forms", "controls", "data_models")},
            "runtime_verified": False}


def _related(finding: dict, meta: dict) -> list[str]:
    result = []
    for row in finding.get("impact_paths", [])[:MAX_RELATIONS]:
        if not isinstance(row, dict) or (row.get("project_id"), row.get("revision")) != (
                meta["project_id"], meta["revision"]) or row.get("runtime_execution_confirmed") is not False:
            continue
        b = row.get("behavior") or {}
        if not isinstance(b, dict):
            continue
        caption = _text(b.get("description")) or _text(b.get("target_id"))
        if caption and caption not in result:
            result.append(caption)
    return result or ["暂无可单独核实的关联功能；需要验证实际调用与依赖。"]


def _doubt(finding: dict, meta: dict, manifest: dict, trusted_refs: dict) -> dict | None:
    if (finding.get("project_id"), finding.get("revision")) != (meta["project_id"], meta["revision"]):
        return None
    if (finding.get("evidence_kind") != "STATIC_HYPOTHESIS" or finding.get("confirmed_defect") is not False or
            finding.get("runtime_execution_confirmed") is not False or finding.get("screenshot_status") != "NOT_OBSERVED"):
        return None
    raw = finding.get("source") or {}
    ref = _ref(raw, meta, manifest)
    if not ref or raw.get("snapshot_bytes_verified") is not True or raw.get("evidence_kind") != "VERIFIED_SOURCE":
        return None
    # Only promote a finding whose exact source reference is also present in
    # the application feature inventory, not a test/build/omitted symbol.
    if trusted_refs.get(ref["ref_id"]) != ref:
        return None
    priority = finding.get("severity")
    if priority not in {"HIGH", "MEDIUM"}:
        return None
    rec = finding.get("recommendation") or {}
    if rec.get("auto_apply") is not False or rec.get("auto_execute") is not False:
        return None
    title = _text(finding.get("title"), 200)
    problem = _text(finding.get("title"))
    cause = _text(finding.get("reason"))
    effect = _text(rec.get("predicted_before_behavior"))
    change = _text(rec.get("description"))
    if not all((title, problem, cause, effect, change)):
        return None
    verify = [_text(v) for v in (finding.get("regression_suggestions") or {}).get("draft_explorations", [])[:MAX_VERIFY]]
    return {"id": finding["id"], "group_id": finding["group_id"], "title": title,
            "priority": priority, "priority_reason": "按已核验静态结构及可能关联范围排序，不是已确认缺陷严重度。",
            "problem": problem, "possible_impact": effect, "possible_cause": cause,
            "suggested_change": change, "related_impact": _related(finding, meta),
            "how_to_verify": [v for v in verify if v] or ["先批准独立预期，在授权隔离副本实际复现、保留证据并回归。"],
            "source_ref": ref, "feature_id": None, "candidate_only": True,
            "evidence_kind": "STATIC_HYPOTHESIS", "confirmed_defect": False,
            "runtime_execution_confirmed": False, "screenshot_status": "NOT_OBSERVED",
            "auto_apply": False, "auto_execute": False, "oracle_status": "NEEDS_USER_APPROVAL"}


def get_project_analysis(project_id: str, revision: str) -> dict:
    """Prepare an automatic summary over *all* bounded available source.

    No user keyword, live path, or arbitrary analysis/model instruction is
    accepted. A historic exact revision stays historic; an absent revision
    cannot silently fall through to the latest project revision.
    """
    if not isinstance(revision, str) or not revision:
        error(422, "INVALID_REVISION", "需要明确的已导入版本。", "revision")
    meta = get_revision(project_id, revision)
    manifest = {row["path"]: row["sha256"] for row in meta["files"]}
    # Reuse all of the existing immutable-source verification. Do not weaken
    # index or source review limits. Manual tree labels are display-only and
    # are not treated as automatically discovered business facts here.
    tree = get_feature_tree(project_id, revision, "all", _apply_manual_labels=False)
    _scope(tree, meta, all_scope=True)
    profile = get_project_profile(project_id, revision)
    _scope(profile, meta)
    review = review_source(project_id, revision, "all")
    _scope(review, meta, all_scope=True)
    if review.get("target_execution") is not False or review.get("model_calls") != 0:
        error(409, "PROJECT_ANALYSIS_UNVERIFIED", "只读分析未取得安全静态结果。")

    inv = tree["inventory"]
    inventory_by_path = {r["path"]: r for r in inv["files"]}
    # Review focus is test-planning metadata, not a generated defect.
    # Use only verified declaration kinds, not function-name guesses.
    focus_by_path = defaultdict(list)
    for kind, rows in (("api_mutation", profile.get("api_endpoints", [])), ("form", profile.get("forms", []))):
        for row in rows:
            path, line = row.get("source_path"), row.get("line")
            if (not isinstance(path, str) or path not in manifest or _SENSITIVE.search(path)
                    or row.get("source_sha256") != manifest[path] or type(line) is not int or line < 1
                    or not (inventory_by_path.get(path) or {}).get("read_for_static_index")):
                continue
            if kind == "api_mutation":
                method = row.get("method")
                if method not in {"POST", "PUT", "PATCH", "DELETE"}:
                    continue
                reason = "已识别可能变更状态的接口声明；需要独立核对权限、输入和结果。"
                verify = "在授权隔离测试环境核对异常输入、重复提交、实际写入及读取一致性；先批准独立预期。"
            else:
                method = None
                reason = "已识别表单声明；需要独立核对输入、提交、刷新和状态。"
                verify = "核对空值、边界、成功/失败反馈及刷新；原生提交未授权时保持阻塞。"
            focus_by_path[path].append({"kind": kind, "method": method, "line": line,
                "priority": "MEDIUM", "reason": reason, "how_to_verify": verify,
                "evidence_kind": "STATIC_TEST_PLANNING_HINT", "runtime_execution_confirmed": False})
    refs = {}
    function_index = {}
    redacted = set()
    modules = []
    known_functions = 0
    known_features = 0
    for node in tree["nodes"]:
        path = node.get("path")
        sensitive_path = isinstance(path, str) and bool(_SENSITIVE.search(path))
        if sensitive_path:
            redacted.add(("path", path))
        module_path = None if sensitive_path else path
        label = _text(node.get("label"), 180) if not sensitive_path else None
        module = {"id": node["id"], "label": label or "敏感标识符相关文件（仅统计）",
                  "path": module_path, "feature_type": node["feature_type"],
                  "capability": node["capability"], "test_status": "NOT_MEASURED",
                  "candidate_only": True, "functions": [], "features": [], "doubt_ids": [],
                  "review_focus": focus_by_path.get(module_path, [])[:8]}
        verified_count = 0
        for refrow in node.get("source_refs", []):
            r = _ref(refrow, meta, manifest)
            if r and refrow.get("basis") == "static":
                refs[r["ref_id"]] = r
                verified_count += 1
            elif isinstance(refrow, dict) and isinstance(refrow.get("symbol"), str) and _SENSITIVE.search(refrow["symbol"]):
                redacted.add(("symbol", refrow.get("ref_id") or refrow["symbol"]))
        for child in node.get("children", []):
            known_features += 1
            typ = child.get("feature_type", "")
            title = _text(child.get("label"), 180)
            if typ == "function":
                known_functions += 1
                rr = child.get("source_refs", [])
                r = _ref(rr[0], meta, manifest) if len(rr) == 1 else None
                if r and refs.get(r["ref_id"]) == r and title and not sensitive_path:
                    function = {"id": child["id"], "label": title, "symbol": r["symbol"],
                                "source_ref": r, "test_status": "NOT_MEASURED", "candidate_only": True,
                                "priority": "NORMAL", "priority_reason": "已识别静态函数声明；尚未评价实际行为或业务重要性。",
                                "doubt_ids": []}
                    module["functions"].append(function)
                    function_index[r["ref_id"]] = function["id"]
                else:
                    redacted.add(("function", child["id"]))
            elif title and not sensitive_path:
                module["features"].append({"id": child["id"], "label": title, "kind": typ,
                                           "test_status": "NOT_MEASURED", "candidate_only": True})
            else:
                redacted.add(("feature", child["id"]))
        module["function_count"] = sum(c.get("feature_type") == "function" for c in node.get("children", []))
        module["feature_count"] = len(node.get("children", []))
        disposition = (inventory_by_path.get(path) or {}).get("disposition")
        if verified_count and module["review_focus"]:
            module["priority"], module["priority_reason"] = "MEDIUM", "存在明确静态表单或状态变更接口声明；建议优先设计验证，尚无故障结论。"
        elif verified_count:
            module["priority"], module["priority_reason"] = "NORMAL", "已识别静态声明；尚未评价实际行为或业务重要性。"
        else:
            module["priority"], module["priority_reason"] = "UNKNOWN", "没有可展示的唯一已核验符号；不可据此认定正确。"
        if disposition == "BINARY_OBSERVATION_ONLY":
            module["priority_reason"] = "仅登记二进制，尚无实际运行、界面或源码证据。"
        modules.append(module)

    doubts = []
    for finding in review.get("findings", []):
        item = _doubt(finding, meta, manifest, refs)
        if item:
            item["feature_id"] = function_index.get(item["source_ref"]["ref_id"])
            doubts.append(item)
    # Preserve finite reviewer ranking and unique group identities. Assign
    # review priority only from that verified static hypothesis, never a
    # name, a known sample number, or an observed/confirmed severity label.
    doubts = doubts[:MAX_DOUBTS]
    by_path = defaultdict(list)
    for row in doubts:
        by_path[row["source_ref"]["path"]].append(row)
    for m in modules:
        matched = by_path[m["path"]]
        if matched:
            m["priority"] = min((d["priority"] for d in matched), key=_PRIORITY.get)
            m["priority_reason"] = "存在该文件的静态疑点，建议优先检查；不代表已有实测失败。"
            m["doubt_ids"] = [d["id"] for d in matched]
        for f in m["functions"]:
            r = f["source_ref"]
            same = [d for d in matched if d["source_ref"]["ref_id"] == r["ref_id"]]
            if same:
                f["priority"] = min((d["priority"] for d in same), key=_PRIORITY.get)
                f["priority_reason"] = "该具体函数存在有限静态规则疑点，尚未实测。"
                f["doubt_ids"] = [d["id"] for d in same]
        # Bind a planning hint to a function only if that exact declaration
        # line belongs to a unique innermost verified function.
        for hint in m["review_focus"]:
            containing = [f for f in m["functions"] if f["source_ref"]["start_line"] <= hint["line"] <= f["source_ref"]["end_line"]]
            containing.sort(key=lambda f: f["source_ref"]["end_line"] - f["source_ref"]["start_line"])
            if containing and (len(containing) == 1 or
                    containing[0]["source_ref"]["end_line"] - containing[0]["source_ref"]["start_line"] <
                    containing[1]["source_ref"]["end_line"] - containing[1]["source_ref"]["start_line"]):
                f = containing[0]
                if f["priority"] == "NORMAL":
                    f["priority"] = "MEDIUM"
                    f["priority_reason"] = hint["reason"]
        m["functions"].sort(key=lambda f: (_PRIORITY[f["priority"]], f["source_ref"]["start_line"], f["id"]))
    modules.sort(key=lambda m: (_PRIORITY[m["priority"]], m["path"] or "", m["id"]))

    shown_modules = modules[:MAX_MODULES]
    rem_f, rem_g = MAX_FUNCTIONS, MAX_FEATURES
    for m in shown_modules:
        m["functions"] = m["functions"][:min(MAX_FUNCTIONS_PER_MODULE, rem_f)]
        m["features"] = m["features"][:min(MAX_FEATURES_PER_MODULE, rem_g)]
        rem_f -= len(m["functions"])
        rem_g -= len(m["features"])
    shown_functions = sum(len(m["functions"]) for m in shown_modules)
    shown_features = sum(len(m["features"]) for m in shown_modules)
    # known_features includes both callable nodes and non-function declaration
    # candidates; it is not a denominator of all application functionality.
    omitted_f = max(0, known_functions - shown_functions)
    omitted_g = max(0, known_features - known_functions - shown_features)
    omitted_m = len(modules) - len(shown_modules)
    review_cov = review.get("coverage", {})
    omitted_d = max(0, len(review.get("findings", [])) - len(doubts))
    raw_not_scanned = sorted(set(inv.get("not_scanned", [])) | set(inv.get("static_ref_gaps", [])))
    safe_not_scanned = []
    for path in raw_not_scanned:
        if isinstance(path, str) and _text(path, 520):
            safe_not_scanned.append(path)
        else:
            redacted.add(("path", path))
    raw_semantic = review_cov.get("omitted_files", [])
    omitted_semantic = [{"path": row["path"], "reason": row["reason"]} for row in raw_semantic
                        if isinstance(row, dict) and isinstance(row.get("path"), str) and row["path"] in manifest
                        and _text(row["path"], 520) and _text(row.get("reason"), 100)]
    for row in review.get("unknowns", []):
        if isinstance(row, dict) and row.get("reason") == "SENSITIVE_IDENTIFIER_OMITTED":
            redacted.add(("semantic", row.get("path")))
    reason_codes = sorted({r.get("reason") for r in review.get("unknowns", [])
                           if isinstance(r, dict) and isinstance(r.get("reason"), str) and _text(r["reason"], 100)}
                          | {r for r in review.get("unknowns", []) if isinstance(r, str) and _text(r, 100)})
    semantic_status = review.get("status", "UNSUPPORTED")
    inventory_complete = inv.get("complete") is True
    # The whole project scope was requested, but static breadth is bounded.
    # A rule scan may finish while other languages and runtime remain unknown.
    partial = (not inventory_complete or profile.get("status") != "IDENTIFIED" or semantic_status != "COMPLETE"
               or any((omitted_m, omitted_f, omitted_g, omitted_d, len(redacted))))
    status = "UNSUPPORTED" if not known_functions and not refs else "PARTIAL" if partial else "READY"
    limitations = [
        "自动读取固定快照的全部可用范围；只读、有限静态分析，不需要先知道函数名。",
        "功能名称和声明均是候选，不代表完整需求、运行覆盖、业务通过或真实根因。",
        "疑点来自有限 JS/TS/Vue 异步共享状态规则；其他风险、语言、业务逻辑仍待验证。",
        "当前分析没有运行项目、探测服务、调用模型、自动修改代码或采集截图。历史运行需另行查看精确证据。",
        "运行覆盖未计算；已列静态功能和未扫描范围均不能记为已测通过。优先级是人工核对顺序，不是业务严重度。",
        "敏感标识符和源文件原文不在自动概要中展开，人工按现有授权入口核对。",
    ]
    if partial:
        limitations.append("存在解析、预算、非受支持规则、输出上限或敏感标识符省略；没有疑点不等于没有问题。")
    if omitted_m or omitted_f or omitted_g:
        limitations.append("概要列表达到展示上限；完整已登记文件及精确源范围请通过功能树继续查看。")
    return {"schema": SCHEMA, "project_id": project_id, "revision": revision,
            "content_digest": meta["content_digest"], "scope": "all", "status": status,
            "profile": _profile(meta, profile), "modules": shown_modules, "doubts": doubts,
            "test_coverage": {"status": "NOT_EVALUATED", "runtime_coverage_confirmed": False,
                              "known_functions": known_functions, "unverified_functions": known_functions,
                              "known_features": known_features, "unverified_features": known_features,
                              "actual_tests_executed_here": 0, "historical_coverage_inferred": False},
            "coverage": {"snapshot_files": _integer(inv, "snapshot_files"), "indexed_files": _integer(inv, "indexed_files"),
                         "source_candidates": _integer(inv, "source_candidates"), "scanned_files": _integer(inv, "scanned_files"),
                         "unscanned_source_count": len(inv.get("not_scanned", [])),
                         "static_ref_gap_count": len(inv.get("static_ref_gaps", [])),
                         "inventory_complete": inventory_complete,
                         "profile_scanned_files": _integer(profile.get("scan", {}), "scanned_files"),
                         "profile_skipped_files": _integer(profile.get("scan", {}), "skipped_files"),
                         "profile_budget_exhausted": profile.get("scan", {}).get("budget_exhausted") is True,
                         "disposition_counts": inv.get("disposition_counts", {}),
                         "semantic_rule_status": semantic_status, "semantic_scanned_files": _integer(review_cov, "scanned_file_count"),
                         "semantic_omitted_file_count": _integer(review_cov, "omitted_file_count"),
                         "semantic_omitted_files": omitted_semantic[:MAX_OMITTED_PATHS],
                         "semantic_omitted_paths_limited": bool(review_cov.get("omitted_truncated")) or _integer(review_cov, "omitted_file_count") > len(omitted_semantic),
                         "unknown_reason_codes": reason_codes,
                         "module_count": len(modules), "omitted_module_count": omitted_m,
                         "omitted_function_count": omitted_f, "omitted_feature_count": omitted_g,
                         "omitted_doubt_count": omitted_d, "redacted_identifier_count": len(redacted),
                         "not_scanned_paths": safe_not_scanned[:MAX_OMITTED_PATHS],
                         "not_scanned_paths_omitted": len(raw_not_scanned) - min(len(safe_not_scanned), MAX_OMITTED_PATHS),
                         "ruleset": review.get("ruleset"), "source_limits": tree["tree_summary"]["limits"]},
            "limitations": limitations, "model_calls": 0, "target_execution": False, "auto_apply": False}


@router.get("/projects/{project_id}/revisions/{revision}/project-analysis")
def project_analysis_route(project_id: str, revision: str, request: Request) -> dict:
    _reject_query(request)
    return get_project_analysis(project_id, revision)
