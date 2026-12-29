"""Read-only, project/revision scoped feature inventory; no target execution.

A source declaration is a candidate, not a business requirement or measured
runtime result. Only the existing immutable snapshot store and bounded syntax
index are used. The desktop classifier reads PE headers, never runs binaries.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import PurePosixPath
from typing import Any
import re
import unicodedata

from fastapi import APIRouter, HTTPException, Request

from .project_profile import build_project_profile
from .source_index import (MAX_SOURCE_FILES, MAX_SOURCE_BYTES, MAX_FILE_BYTES, MAX_SYMBOLS,
                           build_source_index, source_ref, stable_id)
from .v2_common import error
from .v2_projects import (
    _normalize_path, _reject_query, get_revision, list_projects, list_revisions,
    snapshot_file_reader, snapshot_root,
)

router = APIRouter()

SCHEMA = "shipready.feature-tree.v1"
_SOURCE = {
    ".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".html", ".htm", ".vue",
}
_OTHER_SOURCE = {
    ".cs", ".fs", ".vb", ".xaml", ".axaml", ".java", ".kt", ".go", ".rs",
    ".c", ".h", ".cc", ".cpp", ".hpp", ".swift", ".php", ".rb", ".dart", ".sql",
}
_BINARY = {".exe", ".msi", ".dll", ".msix", ".appx"}
_BUILD_DIRS = {
    "dist", "build", "out", "coverage", "target", "obj", "bin", ".output",
    ".next", ".nuxt", ".gradle", "release", "debug",
}
_DEP_DIRS = {
    "node_modules", "vendor", ".venv", "venv", "__pycache__", ".git", ".hg",
    ".svn", "bower_components", "packages-cache", "site-packages", ".cache",
}
_CONTEXT_DIRS = {
    "tests", "test", "__tests__", "__mocks__", "fixtures", "qa", "examples", "docs",
}
_TEST_NAME = re.compile(r"(?:^test_|_test\.py$|\.(?:test|spec)\.[cm]?[jt]sx?$)", re.I)
_SAFE_SYMBOL = re.compile(r"^[\w$<>.]+$", re.UNICODE)
_ID = re.compile(r"ft_[0-9a-f]{32}$")
_MAX_BINARY_PROBES = 12
_MAX_FUNCTION_NODES = 1_200   # independent source_index upper bound
_MAX_PROFILE_FEATURES = 240
_WORDS = {
    # Generic display/keyword hints only. No sample identifiers or expected values.
    "create": "创建", "add": "新增", "insert": "新增", "submit": "提交",
    "save": "保存", "update": "更新", "edit": "编辑", "delete": "删除",
    "remove": "删除", "refresh": "刷新", "reload": "重新加载", "load": "加载",
    "fetch": "读取", "get": "读取", "read": "读取", "list": "列表",
    "search": "搜索", "filter": "筛选", "sort": "排序", "detail": "详情",
    "open": "打开", "close": "关闭", "login": "登录", "logout": "退出登录",
    "signin": "登录", "signout": "退出登录", "relogin": "重新登录",
    "register": "注册", "auth": "认证", "account": "账号", "user": "用户",
    "role": "角色", "permission": "权限", "report": "报告", "export": "导出",
    "import": "导入", "order": "订单", "product": "商品", "task": "任务",
    "run": "运行", "job": "任务", "device": "设备", "status": "状态",
    "case": "用例", "result": "结果", "log": "日志", "monitor": "监控",
    "select": "选择", "switch": "切换", "check": "检查", "validate": "校验",
    "calculate": "计算", "total": "合计", "price": "价格", "quantity": "数量",
    "cancel": "取消", "retry": "重试", "download": "下载", "upload": "上传",
    "project": "项目", "revision": "版本", "version": "版本", "item": "条目",
    "record": "记录", "data": "数据", "page": "页面", "request": "请求",
    "response": "响应", "application": "应用", "config": "配置", "file": "文件",
    "folder": "目录", "button": "按钮", "state": "状态", "event": "事件",
    "history": "历史", "regression": "回归", "compare": "比较",
    "parse": "解析", "build": "构建", "source": "源码",
}
_STOP = {"the", "a", "an", "please", "find", "show", "review", "check", "with", "in"}


def _word_parts(text: str) -> list[str]:
    expanded = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", text)
    return [part.casefold() for part in re.findall(r"[A-Za-z0-9]+|[\u3400-\u9fff]+", expanded)]


def _display_label(symbol: str) -> str:
    words = _word_parts(symbol.split(".")[-1])
    translated = [_WORDS.get(word, word) for word in words]
    return (" ".join(translated) + f" ({symbol})") if words and any(w in _WORDS for w in words) else symbol


def _scope(scope: str) -> tuple[str, str | None]:
    if not isinstance(scope, str) or not scope or len(scope) > 650 or any(
        unicodedata.category(c) in {"Cc", "Cf", "Cs"} for c in scope
    ):
        error(422, "INVALID_FEATURE_SCOPE", "扫描范围无效；请选择全部、已导入文件、目录或功能。", "scope")
    if scope == "all":
        return "all", None
    kind, colon, target = scope.partition(":")
    if not colon or not target:
        error(422, "INVALID_FEATURE_SCOPE", "使用 all、file:路径、directory:路径、feature:编号或 text:关键词。", "scope")
    if kind in {"file", "directory"}:
        normalized = _normalize_path(target)
        if target != normalized:
            error(422, "INVALID_FEATURE_SCOPE", "范围需要快照中的精确规范路径。", "scope")
    elif kind == "feature":
        if not _ID.fullmatch(target):
            error(422, "INVALID_FEATURE_SCOPE", "功能编号无效；请重新选择当前版本的功能。", "scope")
    elif kind == "text":
        if len(target) > 200 or not 1 <= len(_search_terms(target)) <= 8:
            error(422, "INVALID_FEATURE_SCOPE", "关键词为空或过长，请缩小范围。", "scope")
    else:
        error(422, "INVALID_FEATURE_SCOPE", "不支持该扫描范围类型。", "scope")
    return kind, target


def _search_terms(value: str) -> list[str]:
    terms = []
    chinese = sorted(set(_WORDS.values()), key=lambda w: (-len(w), w))
    for word in _word_parts(value):
        if word in _STOP:
            continue
        if re.fullmatch(r"[\u3400-\u9fff]+", word):
            # Extract only generic common operation/entity words if the
            # contiguous phrase contains them; otherwise literal match.
            remaining = word
            found = []
            for item in chinese:
                if item in remaining:
                    found.append(item)
                    remaining = remaining.replace(item, " ")
            terms.extend(found or [word])
        else:
            terms.append(word)
    terms = list(dict.fromkeys(terms))
    # Request framing words are not required matches when substantive
    # operation/entity words occur. A standalone operation remains searchable.
    if len(terms) > 1:
        terms = [word for word in terms if word not in {"检查", "查看", "分析", "check"}] or terms
    return terms


def _matches(node: dict, terms: list[str]) -> bool:
    parts = [node["label"], node.get("effective_label") or node["label"],
             node.get("path") or "", node["feature_type"], *node["paths"]]
    parts += [v["symbol"] for v in node["source_refs"]]
    text = " ".join(parts).casefold()
    normalized = " ".join(_word_parts(text))
    synonyms = " ".join(_WORDS.get(word, word) for word in _word_parts(text))
    return all(term in text or term in normalized or term in synonyms for term in terms)


def _disposition(path: str, entry: str | None) -> str:
    p = PurePosixPath(path)
    parents = {v.casefold() for v in p.parts[:-1]}
    ext = p.suffix.casefold()
    if parents & _DEP_DIRS:
        return "DEPENDENCY_NOT_SCANNED"
    if parents & _BUILD_DIRS:
        # Native executable build output may be deliberately selected for
        # observation; read only its header, never analyze it as source.
        return "BINARY_OBSERVATION_ONLY" if ext in _BINARY else "BUILD_ARTIFACT_NOT_SCANNED"
    if parents & _CONTEXT_DIRS or _TEST_NAME.search(p.name):
        return "TEST_OR_CONTEXT_NOT_SCANNED"
    if ext in _SOURCE:
        return "SOURCE_CANDIDATE"
    if ext in _OTHER_SOURCE:
        return "LANGUAGE_INVENTORY_ONLY"
    if ext in _BINARY:
        return "BINARY_OBSERVATION_ONLY"
    return "NON_SOURCE_NOT_SCANNED"


def _binary_format(path: str, reader) -> dict:
    """Classify a registered binary only from a verified bounded header."""
    body = reader(path)
    ext = PurePosixPath(path).suffix.lower()
    result = {"format": "UNRECOGNIZED_BINARY", "machine": None}
    if ext in {".exe", ".dll"} and len(body) >= 64 and body[:2] == b"MZ":
        offset = int.from_bytes(body[60:64], "little")
        if 64 <= offset <= len(body) - 24 and body[offset:offset + 4] == b"PE\x00\x00":
            machine = int.from_bytes(body[offset + 4:offset + 6], "little")
            flags = int.from_bytes(body[offset + 22:offset + 24], "little")
            result = {
                "format": "PE_HEADER_ONLY",
                "machine": {0x14C: "x86", 0x8664: "x64", 0xAA64: "arm64"}.get(machine, "other"),
                "dll_flag": bool(flags & 0x2000),
            }
    elif ext == ".msi" and body.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        result = {"format": "COMPOUND_FILE_HEADER_ONLY", "machine": None}
    elif ext in {".msix", ".appx"} and body.startswith(b"PK\x03\x04"):
        result = {"format": "ZIP_CONTAINER_HEADER_ONLY", "machine": None}
    return result


def _capabilities(meta: dict, inventory_records: list[dict]) -> dict:
    files = meta["files"]
    paths = [row["path"] for row in files]
    windows = any(PurePosixPath(path).suffix.casefold() in _BINARY | {".xaml", ".axaml", ".csproj", ".sln", ".vcxproj"}
                  for path in paths)
    has_web = meta.get("entry") is not None or any(PurePosixPath(p).suffix.casefold() in {".vue", ".html", ".htm", ".tsx", ".jsx"} for p in paths)
    authorized = meta.get("mode") in {"service", "combined"} and meta.get("service", {}).get("authorized") is True
    static_ready = meta.get("mode") == "static" and meta.get("static_ready") is True
    return {
        "web_static": {
            "status": "RUNNABLE" if static_ready else "STATIC_ONLY" if has_web else "UNTESTED",
            "reason": "VERIFIED_SNAPSHOT_ENTRY_NEEDS_APPROVED_CASE" if static_ready else "NO_READY_STATIC_ENTRY",
            "execution_lane": "STRICT_SANDBOX", "actual_run": False,
        },
        "backend_api": {
            "status": "UNTESTED" if authorized else "STATIC_ONLY" if paths else "BLOCKED",
            "reason": "AUTHORIZED_LOOPBACK_REGISTERED_NOT_PROBED" if authorized else "NO_AUTHORIZED_SERVICE",
            "execution_lane": "APPROVED_API_REPLAY", "actual_run": False,
        },
        "desktop": {
            "status": "BLOCKED" if windows else "UNTESTED",
            "reason": "NO_QUALIFIED_NATIVE_ISOLATION_OR_EXECUTOR" if windows else "NO_DESKTOP_CANDIDATE",
            "execution_lane": None, "actual_run": False,
            "binary_count": sum(row["disposition"] == "BINARY_OBSERVATION_ONLY" for row in inventory_records),
        },
        "source": {
            "status": "STATIC_ONLY" if any(row["disposition"] in {"SOURCE_CANDIDATE", "LANGUAGE_INVENTORY_ONLY"}
                                          for row in inventory_records) else "UNTESTED",
            "reason": "STATIC_CANDIDATES_NOT_RUNTIME_BINDING",
        },
        "native_forms": {"status": "BLOCKED", "reason": "STRICT_SANDBOX_NATIVE_FORM_RESTRICTION"},
        "owner": {"status": "BLOCKED", "reason": "OWNER_QUALIFICATION_REQUIRED"},
        "commands_executed": False, "programs_launched": False, "service_probed": False, "model_calls": 0,
        "commands_scope": "IMPORTED_TARGET_COMMANDS_ONLY", "syntax_index": "PLATFORM_BOUNDED_STATIC_PARSERS",
    }


def _refs(index, path: str) -> list[dict]:
    rows = []
    for symbol in sorted(index.symbols.values(), key=lambda s: (s.start_line, s.end_line, s.symbol, s.ref_id)):
        if symbol.path != path or symbol.parse_quality != "static" or not _SAFE_SYMBOL.fullmatch(symbol.symbol):
            continue
        expected = index.source_file_hashes.get(path)
        if not expected:
            continue
        rows.append({
            **source_ref(index, symbol, reason="STATIC_SYNTAX_DECLARATION"),
            "source_file_sha256": expected,
        })
    return rows


def _path_tag(meta: dict, path: str | None) -> str:
    # Opaque, revision-scoped locator. Exact feature identity is re-derived
    # after parsing the matching verified file. This is not authorization.
    return stable_id("slot", meta["project_id"], meta["revision"], path).split("_", 1)[1][:16]


def _node(meta: dict, kind: str, feature_type: str, label: str, path: str | None,
          refs: list[dict], children: list[dict], identity: tuple, *, capability: str,
          basis: str, verified: bool, location: dict | None = None) -> dict:
    return {
        "id": "ft_" + _path_tag(meta, path) + stable_id("identity", meta["project_id"],
                    meta["revision"], path, kind, feature_type, *identity).split("_", 1)[1][:16],
        "kind": kind, "feature_type": feature_type, "label": label, "path": path,
        "paths": [path] if path is not None else [],
        "source_ref_ids": [ref["ref_id"] for ref in refs], "source_refs": refs,
        "children": children, "capability": capability, "test_status": "UNTESTED",
        "basis": basis, "verified_source": verified, "candidate_only": True,
        "location": location,
    }


def _filtered(nodes: list[dict], kind: str, target: str | None) -> tuple[list[dict], str | None]:
    if kind != "feature" and kind != "text":
        return nodes, None
    result = []
    for node in nodes:
        if kind == "feature" and node["id"] == target:
            return [node], node["id"]
        if kind == "text" and _matches({**node, "source_refs": []}, _search_terms(target or "")):
            result.append(node)
            continue
        children = [
            child for child in node["children"] if child["id"] == target
        ] if kind == "feature" else [
            child for child in node["children"]
            if _matches(child, _search_terms(target or ""))
        ]
        if children:
            # Do not allow a selected leaf to silently expand to unrelated
            # siblings, even though the parent file remains a scoped path.
            refs = {r["ref_id"]: r for child in children for r in child["source_refs"]}
            result.append({**node, "children": children, "source_ref_ids": list(refs),
                           "source_refs": list(refs.values())})
            if kind == "feature":
                return result, target
    if kind == "feature":
        error(404, "FEATURE_NOT_FOUND", "当前选定版本未找到该功能；请重新加载功能树。", "scope")
    return result, None


def _duplicates(meta: dict) -> dict:
    # Historical import is preserved; only offer a read-only recovery hint.
    if not meta["files"]:
        return {"matches": [], "status": "NO_FILE_CONTENT_COMPARISON"}
    candidates = list_projects() + list_revisions(meta["project_id"])
    matches = []
    seen = set()
    for row in candidates:
        key = row["project_id"], row["revision"]
        if key in seen or key == (meta["project_id"], meta["revision"]):
            continue
        seen.add(key)
        if all(row.get(k) == meta.get(k) for k in ("content_digest", "mode", "entry", "service")):
            matches.append({"project_id": key[0], "revision": key[1]})
        if len(matches) == 10:
            break
    return {"matches": matches, "status": "DUPLICATE_SNAPSHOT" if matches else "NO_MATCH_IN_CURRENT_HISTORY",
            "recovery": "相同快照已存在，可选择其版本继续；不会自动合并、删除或覆盖。" if matches else None}


def get_feature_tree(project_id: str, revision: str, scope: str = "all", *,
                     _full_feature_scan: bool = False, _apply_manual_labels: bool = True) -> dict[str, Any]:
    """Build one bounded inventory. An explicit revision is always required."""
    kind, target = _scope(scope)
    if not isinstance(revision, str) or not revision:
        error(422, "INVALID_REVISION", "请选择明确的项目版本。", "revision")
    try:
        meta = get_revision(project_id, revision)
    except HTTPException as exc:
        if exc.status_code == 404:
            error(404, "REVISION_NOT_FOUND", "项目或版本不存在；重新选择已导入版本后再扫描。", "revision")
        raise
    # Reject tampered snapshot files, path/manifest inconsistencies and links,
    # including files excluded from semantic scanning; never analyze a live path.
    root = snapshot_root(project_id, revision)
    reader = snapshot_file_reader(meta)
    all_files = sorted(meta["files"], key=lambda x: x["path"])
    selected = [
        row for row in all_files if kind not in {"file", "directory"}
        or (row["path"] == target if kind == "file" else row["path"].startswith(str(target) + "/"))
    ]
    if kind in {"file", "directory"} and not selected:
        error(404, "SCOPE_PATH_NOT_FOUND", "该路径不在当前导入版本中；请选择精确路径。", "scope")
    if kind == "feature" and not _full_feature_scan:
        # Re-open a leaf discovered by a narrowed scan even if that file was
        # beyond the global index budget, without relying on a stale cache.
        # Never choose between homonymous/ambiguous locator candidates.
        candidates = [row for row in all_files if _path_tag(meta, row["path"]) == target[3:19]]
        service_tag = meta.get("mode") in {"service", "combined"} and _path_tag(meta, None) == target[3:19]
        if len(candidates) + int(service_tag) != 1:
            error(404, "FEATURE_NOT_FOUND", "功能编号不属于当前版本；请重新选择功能树。", "scope")
        selected = candidates
    entry = meta.get("entry")
    dispositions = {row["path"]: _disposition(row["path"], entry) for row in all_files}
    selected_paths = {row["path"] for row in selected}
    eligible = [row for row in selected if dispositions[row["path"]] == "SOURCE_CANDIDATE"]
    index = build_source_index(root, {**meta, "files": eligible})
    profile = build_project_profile({**meta, "files": eligible}, reader)
    profile_features = defaultdict(list)
    for feature in profile.get("features", [])[:_MAX_PROFILE_FEATURES]:
        if feature.get("source_path") in index.texts and feature.get("source_sha256") == index.source_file_hashes.get(feature["source_path"]):
            profile_features[feature["source_path"]].append(feature)

    nodes = []
    inventory_records = []
    scanned = set(index.texts)
    indexed_paths = set()
    function_count = 0
    binary_probes = 0
    for row in all_files:
        path = row["path"]
        disposition = dispositions[path]
        within_scope = path in selected_paths
        record = {"path": path, "bytes": row["size"], "sha256": row["sha256"],
                  "disposition": disposition, "in_scan_scope": within_scope,
                  "read_for_static_index": path in scanned, "symbols_indexed": False,
                  "scan_reason": ("OUTSIDE_SELECTED_SCOPE" if not within_scope else
                                  disposition if disposition != "SOURCE_CANDIDATE" else
                                  "STATIC_TEXT_READ" if path in scanned else "BUDGET_OR_ENCODING_UNAVAILABLE")}
        inventory_records.append(record)
        if not within_scope:
            continue
        ext = PurePosixPath(path).suffix.lower()
        refs = _refs(index, path) if path in scanned else []
        if refs:
            record["symbols_indexed"] = True
            indexed_paths.add(path)
        record["symbol_status"] = ("VERIFIED_STATIC_REFS" if refs else
                                   "NO_VERIFIED_SYMBOLS_OR_INDEX_LIMIT" if path in scanned else
                                   "NOT_INDEXED")
        leaves = []
        page = ext in {".vue", ".html", ".htm", ".jsx", ".tsx"}
        is_entry = path == entry and meta.get("mode") == "static" and meta.get("static_ready") is True
        if disposition == "SOURCE_CANDIDATE":
            capability = "RUNNABLE" if is_entry else "STATIC_ONLY"
            feature_type = "page_module" if page else "source_module"
            why = "static"
            for ref in refs:
                if ref["symbol"] == "<module>" or function_count >= _MAX_FUNCTION_NODES:
                    continue
                function_count += 1
                leaves.append(_node(meta, "feature", "function", _display_label(ref["symbol"]),
                    path, [ref], [], (ref["ref_id"],), capability="STATIC_ONLY", basis="static", verified=True,
                    location={"path": path, "line": ref["start_line"], "sha256": row["sha256"]}))
            for feat in profile_features[path]:
                line = feat.get("line")
                if type(line) is not int or not 1 <= line <= len(index.texts[path].splitlines()):
                    continue
                containing = [ref for ref in refs if ref["symbol"] != "<module>" and ref["start_line"] <= line <= ref["end_line"]]
                containing.sort(key=lambda r: (r["end_line"] - r["start_line"], r["ref_id"]))
                if len(containing) > 1 and (containing[0]["end_line"]-containing[0]["start_line"]) == (containing[1]["end_line"]-containing[1]["start_line"]):
                    containing = []
                leaves.append(_node(meta, "feature", feat["kind"], feat["title"], path, containing[:1], [],
                    (feat["id"],), capability=capability if feat["kind"] == "page" else "STATIC_ONLY",
                    basis="static", verified=True, location={"path": path, "line": line, "sha256": row["sha256"]}))
            # A parsed/no-symbol page remains an inventory candidate. Empty,
            # unsupported or over-budget files never get guessed source lines.
            if not leaves:
                leaves.append(_node(meta, "feature", "page" if page else "source_file", "页面候选" if page else "文件候选",
                    path, [], [], (path, "file"), capability=capability, basis="inventory", verified=False))
        elif disposition == "BINARY_OBSERVATION_ONLY":
            capability, feature_type, why = "BLOCKED", "desktop_binary", "inventory"
            info = {"format": "HEADER_NOT_INSPECTED_BUDGET", "machine": None}
            if binary_probes < _MAX_BINARY_PROBES:
                binary_probes += 1
                info = _binary_format(path, reader)
            record["binary"] = info
            leaf = _node(meta, "feature", "binary_target", "程序行为与界面尚未观察", path, [], [],
                         (path, "binary"), capability="BLOCKED", basis="inventory", verified=False)
            leaf["desktop"] = {**info, "observed": False, "source_available": False,
                               "source_binding_verified": False, "launch_authorized": False,
                               "reason": "需要独立隔离环境、明确授权与桌面观察器；当前未启动。"}
            leaves.append(leaf)
        elif disposition == "LANGUAGE_INVENTORY_ONLY":
            capability, feature_type, why = "STATIC_ONLY", "unsupported_source_module", "inventory"
            leaves.append(_node(meta, "feature", "source_file", "仅文件清单：暂不解析该语言", path, [], [],
                (path, "unsupported"), capability=capability, basis="inventory", verified=False))
        elif is_entry:
            capability, feature_type, why = "RUNNABLE", "artifact_entry", "inventory"
            leaves.append(_node(meta, "feature", "page", "已注册静态构建入口（未测）", path, [], [],
                (path, "artifact"), capability=capability, basis="inventory", verified=False))
        else:
            continue
        label = PurePosixPath(path).name
        module_verified = bool(refs) or any(leaf["verified_source"] for leaf in leaves)
        node = _node(meta, "module", feature_type, label, path, refs, leaves, (path,),
                     capability=capability, basis=why if module_verified else "inventory",
                     verified=module_verified)
        nodes.append(node)
    if meta.get("mode") in {"service", "combined"} and kind not in {"file", "directory"}:
        service_leaf = _node(meta, "feature", "service_target", "已注册回环服务（未探测）", None, [], [],
                            ("service_target",), capability="STATIC_ONLY", basis="inventory", verified=False)
        nodes.append(_node(meta, "module", "service_module", "服务目标", None, [], [service_leaf], ("service",),
                           capability="STATIC_ONLY", basis="inventory", verified=False))

    if _apply_manual_labels:
        from .v6_feature_labels import annotate_feature_nodes
        nodes = annotate_feature_nodes(project_id, revision, nodes,
                                       all_modules=kind in {"all", "text"} or _full_feature_scan)
    try:
        visible, feature_id = _filtered(nodes, kind, target)
    except HTTPException as exc:
        # Some framework profile features depend on declarations in other
        # files. If file-only reconstruction cannot reproduce an exact ID,
        # try the full bounded static index once, never a fuzzy match.
        if kind == "feature" and not _full_feature_scan and exc.status_code == 404:
            return get_feature_tree(project_id, revision, scope, _full_feature_scan=True,
                                    _apply_manual_labels=_apply_manual_labels)
        raise
    # A feature leaf scope resolves to its exact verified reference(s), not
    # all symbols in the same module. Unknown text is a valid empty result.
    resolved_paths = sorted({p for node in visible for p in node["paths"]})
    if kind in {"file", "directory"}:
        # Exact explicit file scope is retained also when unsupported or
        # excluded; review can report a reason rather than widen to all.
        resolved_paths = sorted(row["path"] for row in selected)
    resolved_refs = sorted({r for node in visible for r in node["source_ref_ids"]})
    counts = dict(sorted(Counter(dispositions.values()).items()))
    limitations = [
        {"code": "STATIC_CANDIDATES_ONLY", "detail": "名称与静态结构只能提供候选，不代表需求、可达性、正确性或运行覆盖。"},
        {"code": "NO_AUTOMATIC_EXECUTION", "detail": "导入和功能树不启动项目、脚本、EXE、网络服务，也不调用模型。"},
        {"code": "BOUNDED_SCOPE", "detail": "源代码语法索引具有文件、字节和符号预算；未扫文件不是不存在。可用精确文件/目录范围重新扫描。"},
        {"code": "CACHE_AND_CANCEL_BOUNDARY", "detail": "同一不可变版本复用已验证语法索引；跨版本增量解析尚未实现。关闭请求不保证服务器解析立即停止；只读扫描可重新发起，不产生被测项目副作用。"},
    ]
    if index.limitations:
        limitations.append({"code": "STATIC_INDEX_PARTIAL", "detail": "语法或索引覆盖不完整，未知动态关系不推断。"})
    if kind == "text":
        limitations.append({"code": "KEYWORD_SCOPE_ONLY", "detail": "关键词按文件名、符号名及自动/手工名称的通用中英文关键词匹配，并非语义理解。无匹配时试用目录或准确文件。"})
    if any(r["disposition"] in {"LANGUAGE_INVENTORY_ONLY", "BINARY_OBSERVATION_ONLY"} for r in inventory_records):
        limitations.append({"code": "NATIVE_OR_LANGUAGE_UNSUPPORTED", "detail": "暂不解析此语言/原生二进制的符号，也不提供虚构行号或运行截图。"})
    unscanned = [r["path"] for r in inventory_records if r["disposition"] == "SOURCE_CANDIDATE"
                 and r["in_scan_scope"] and not r["read_for_static_index"]]
    return {
        "schema": SCHEMA, "project_id": project_id, "revision": revision,
        "content_digest": meta["content_digest"], "scope": scope, "nodes": visible,
        "tree_summary": {
            "module_count": len(visible), "feature_count": sum(len(n["children"]) for n in visible),
            "initial_expansion": "COLLAPSED_MODULES", "source_text_included": False,
            "manual_organization": "DISPLAY_ONLY",
            "limits": {"source_files": MAX_SOURCE_FILES, "source_bytes": MAX_SOURCE_BYTES,
                       "bytes_per_source_file": MAX_FILE_BYTES, "symbols": MAX_SYMBOLS,
                       "profile_features": _MAX_PROFILE_FEATURES, "binary_headers": _MAX_BINARY_PROBES},
        },
        "scope_resolution": {"scope": scope, "paths": resolved_paths, "source_ref_ids": resolved_refs,
                             "feature_id": feature_id, "matched_modules": len(visible),
                             "keyword_terms": _search_terms(target or "") if kind == "text" else []},
        "inventory": {
            "snapshot_files": len(all_files), "selected_files": len(selected),
            "source_candidates": len(eligible), "scanned_files": len(scanned), "indexed_files": len(indexed_paths),
            "disposition_counts": counts, "files": inventory_records,
            "not_scanned": unscanned,
            "static_ref_gaps": sorted(scanned - indexed_paths),
            "complete": not unscanned and not index.limitations and not (scanned - indexed_paths),
            "cache_policy": "REVISION_PINNED_VERIFIED_SYNTAX_INDEX_REUSE",
            "ignored_on_import": meta.get("ignored", [])[:200],
            "ignored_on_import_count": len(meta.get("ignored", [])),
            "ignored_on_import_omitted": max(0, len(meta.get("ignored", [])) - 200),
        },
        "capabilities": _capabilities(meta, inventory_records),
        "limitations": limitations,
        "import_feedback": _duplicates(meta),
    }


def resolve_feature_scope(project_id: str, revision: str, scope: str = "all") -> dict[str, Any]:
    """05 consumes exact known static refs and paths, never caller-proposed ones."""
    resolution = get_feature_tree(project_id, revision, scope)["scope_resolution"]
    return {key: resolution[key] for key in ("scope", "paths", "source_ref_ids", "feature_id")}


@router.get("/projects/{project_id}/revisions/{revision}/feature-tree")
def feature_tree_route(project_id: str, revision: str, request: Request, scope: str = "all") -> dict[str, Any]:
    _reject_query(request, {"scope"})
    return get_feature_tree(project_id, revision, scope)
