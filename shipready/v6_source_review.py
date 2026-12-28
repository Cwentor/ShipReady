"""Bounded, read-only V6 source review over the selected immutable snapshot.

Specific syntax risks are hypotheses, not defects, calls, test verdicts or
permission to run or modify the target. Uses only the platform's existing
TypeScript compiler as a syntax parser in a fixed local script.
"""
from __future__ import annotations

from html.parser import HTMLParser
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
from typing import Any

from .source_index import SourceIndex, Symbol, build_source_index, digest, stable_id
from .source_graph import build_dependency_graph
from .source_parameter_impact import usage
from .impact import build_impact

SCHEMA = "shipready.source-review.v1"
RULESET = "async-identity-state-v1"
_MAX_FINDINGS = 30
_MAX_PATHS = 12
_MAX_OMITTED = 100
_JS_EXTS = {".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx"}
_SOURCE_EXTS = _JS_EXTS | {".vue", ".html", ".htm", ".py"}
_OMIT_DIRS = {"node_modules", "vendor", "dist", "build", "coverage", "__pycache__", ".git",
              ".venv", "venv", ".cache", "third_party", "generated"}
_WORD = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]{0,79}")
_SAFE_DOTTED = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*(?:\.[A-Za-z_$][A-Za-z0-9_$]*){0,6}")
_SENSITIVE = re.compile(r"password|secret|token|cookie|authorization|api_?key|private_?key|credential", re.I)

_RULES = {
    "ASYNC_MISSING_ERROR_SCOPE": ("旧请求的错误可能更新新对象", "HIGH",
        "异步请求捕获共享对象的键，异常分支有基于异常的共享状态赋值，但没有匹配该请求的身份或代次守卫。",
        "失败分支写入错误状态前核对本次捕获的对象键及递增请求代次；保留当前请求自身的失败提示。"),
    "ASYNC_IDENTITY_ONLY_SUCCESS": ("同一对象的旧响应可能覆盖较新状态", "HIGH",
        "异步读取之后的共享状态赋值有对象键检查，但未发现等效的请求代次检查；同键重复读取仍可能乱序。",
        "为每次读取分配独立递增代次，成功与失败写入前同时核对对象键与代次。"),
    "ASYNC_MISSING_SUCCESS_SCOPE": ("旧请求的成功结果可能更新新对象", "HIGH",
        "异步读取捕获了共享对象键，结果赋值前没有识别到对象键或请求代次的返回守卫。",
        "在所有异步结果写入共享状态之前，核对当前对象键与该次请求代次。"),
    "ASYNC_IDENTITY_ONLY_ERROR": ("同一对象的旧错误可能覆盖新状态", "MEDIUM",
        "成功分支可观察到代次守卫，而错误分支仅核对对象键，不能区分同键多次读取。",
        "让失败分支沿用成功分支的对象键及请求代次守卫，而不是屏蔽全部错误。"),
}
_UNKNOWN_LABELS = {
    "SYNTAX_ERRORS": "语法错误，未猜测语义。",
    "SYNTAX_BUDGET_OR_PARSER_FAILURE": "语法分析达到预算或失败。",
    "MULTIPLE_AWAITS_OR_BRANCHES": "多处 await 或分支数据流尚不支持。",
    "POSSIBLE_LIFECYCLE_CONTROL": "存在 finally 或生命周期控制，未推断竞态。",
    "UNSUPPORTED_AWAIT_SHAPE": "非受支持的直接 await 结构，未推断竞态。",
    "IDENTITY_CAPTURE_UNKNOWN": "没有唯一可核实的共享对象键捕获及调用参数。",
    "SENSITIVE_IDENTIFIER_OMITTED": "可能敏感的标识符已按保护规则省略，需要人工审查；未输出其名称或值。",
    "POSSIBLE_SERIALIZATION_OR_CANCELLATION": "可能存在串行化、取消或其他控制，未推断缺少守卫。",
    "UNRESOLVED_POST_AWAIT_GUARD": "等待后存在不支持的守卫或控制流，未推断缺陷。",
    "FINDING_BUDGET": "疑点数量达到预算。",
}


def _safe_name(text: Any) -> str | None:
    if isinstance(text, str) and len(text) <= 160 and _SAFE_DOTTED.fullmatch(text) and not _SENSITIVE.search(text):
        return text
    return None


def _canonical(path: Any) -> bool:
    return isinstance(path, str) and 0 < len(path) <= 520 and "\\" not in path and ":" not in path and (
        not PurePosixPath(path).is_absolute() and PurePosixPath(path).as_posix() == path and
        all(p not in {".", ".."} for p in PurePosixPath(path).parts))


def _excluded(path: str) -> str | None:
    p = PurePosixPath(path)
    if any(part.casefold() in _OMIT_DIRS for part in p.parts[:-1]):
        return "DEPENDENCY_OR_BUILD_OUTPUT"
    if p.name.casefold().endswith((".min.js", ".min.mjs", ".map", ".d.ts")):
        return "GENERATED_OR_DECLARATION_FILE"
    if p.suffix.lower() not in _SOURCE_EXTS:
        return "NON_SOURCE_OR_UNSUPPORTED_EXTENSION"
    return None


def _script_inputs(index: SourceIndex, selected_paths: set[str]) -> tuple[list[dict], list[dict]]:
    items, omitted = [], []
    for path in sorted(selected_paths):
        text = index.texts.get(path)
        if text is None:
            omitted.append({"path": path, "reason": "NOT_VERIFIED_OR_INDEX_BUDGET"})
            continue
        ext = PurePosixPath(path).suffix.lower()
        if ext in _JS_EXTS:
            items.append({"key": path, "path": path, "ext": ext, "text": text, "offset": 0})
        elif ext in {".vue", ".html", ".htm"}:
            scripts = []
            for i, match in enumerate(re.finditer(r"(?is)<script\b([^>]*)>(.*?)</script\s*>", text)):
                attrs, body = match.groups()
                if re.search(r"\bsrc\s*=", attrs, re.I) or not body.strip():
                    continue
                type_ = re.search(r"\btype\s*=\s*['\"]([^'\"]+)['\"]", attrs, re.I)
                if type_ and type_[1].lower() not in {"module", "text/javascript", "application/javascript"}:
                    continue
                lang = ".ts" if re.search(r"\blang\s*=\s*['\"]ts['\"]", attrs, re.I) else ".js"
                scripts.append({"key": f"{path}::{i}", "path": path, "ext": lang, "text": body,
                                "offset": text[:match.start(2)].count("\n")})
            if len(scripts) != 1:
                omitted.append({"path": path, "reason": "NO_UNIQUE_INLINE_SCRIPT"})
            else:
                items.extend(scripts)
        else:
            omitted.append({"path": path, "reason": "STATIC_GRAPH_ONLY_RULE_UNSUPPORTED_LANGUAGE"})
    return items[:160], omitted


def _parse_scripts(items: list[dict]) -> tuple[list[dict], str | None]:
    if not items:
        return [], None
    node = shutil.which("node")
    compiler = Path(__file__).resolve().parent.parent / "frontend" / "node_modules" / "typescript" / "lib" / "typescript.js"
    parser = Path(__file__).resolve().with_name("v6_source_review_ts.cjs")
    if not node or not compiler.is_file() or not parser.is_file():
        return [], "PLATFORM_TYPESCRIPT_PARSER_UNAVAILABLE"
    # No project cwd, NODE_OPTIONS/NODE_PATH, preload, user compiler config,
    # package resolution in the imported project, or network requests.
    allowed = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "LANG"}
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    try:
        process = subprocess.run([node, str(parser), str(compiler)], input=json.dumps(items, ensure_ascii=False).encode("utf-8"),
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=20, env=env,
                                 cwd=compiler.parent, check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if len(process.stdout) > 4 * 1024 * 1024:
            return [], "PARSER_OUTPUT_BUDGET"
        rows = json.loads(process.stdout)
        if not isinstance(rows, list):
            return [], "PARSER_INVALID_RESULT"
        return rows, None
    except (OSError, subprocess.SubprocessError, ValueError, TypeError):
        return [], "PLATFORM_TYPESCRIPT_PARSER_UNAVAILABLE_OR_BUDGET"


class _TemplateReads(HTMLParser):
    """Simple literal Vue template reads with scope-shadow refusal."""
    def __init__(self, offset: int, roots: set[str]):
        super().__init__(convert_charrefs=True)
        self.offset = offset
        self.roots = roots
        self.rows = []
        self.actions = []
        self.shadowed = set()
        self.stack: list[tuple[str, str | None]] = []

    def _read(self, value: str, kind: str, tag: str, target: str | None, line: int):
        if len(self.rows) >= 100:
            return
        # Only a simple name/member read, optionally boolean-negated; no
        # interpolation execution, arbitrary expressions, or name similarity.
        m = re.fullmatch(r"\s*!?([A-Za-z_$][A-Za-z0-9_$]*(?:\??\.[A-Za-z_$][A-Za-z0-9_$]*){0,6})\s*", value)
        if not m:
            return
        expr = m[1].replace("?.", ".")
        if expr.split(".")[0] in self.roots and _safe_name(expr):
            self.rows.append({"field": expr, "line": line, "tag": tag[:60], "binding": kind, "target_id": target})

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        target = values.get("data-testid") or values.get("id")
        if not isinstance(target, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,120}", target) or _SENSITIVE.search(target):
            target = None
        line = self.offset + self.getpos()[0]
        for key, val in attrs:
            if not isinstance(val, str):
                continue
            if key == "v-for":
                parts = re.split(r"\s+(?:of|in)\s+", val, maxsplit=1)
                self.shadowed.update(_WORD.findall(parts[0]))
                if len(parts) == 2:
                    self._read(parts[1], "v-for source", tag, target, line)
            elif key.startswith(("v-slot", "#")):
                self.shadowed.update(_WORD.findall(val))
            elif re.fullmatch(r"(?:@|v-on:)(?:click|change|input|submit)(?:\.(?:prevent|stop|self|once)){0,3}", key):
                # Only a uniquely named directly bound same-SFC function or
                # zero-argument call, including the ordinary `void f()` form;
                # no event argument expressions, dynamic keys or alias guesses.
                match=re.fullmatch(r"\s*(?:(?:void\s+)?([A-Za-z_$][A-Za-z0-9_$]*)\s*\(\s*\)|([A-Za-z_$][A-Za-z0-9_$]*))\s*",val)
                if match and len(self.actions)<100 and sum(k==key for k,_ in attrs)==1:
                    handler=match[1] or match[2]
                    if _safe_name(handler):
                        self.actions.append({"handler":handler,"line":line,"column":self.getpos()[1]+1,
                            "kind":"template_event_candidate","event":key.split(":")[-1].lstrip("@").split(".")[0],
                            "repeatable":".once" not in key,"target_id":target})
            elif key in {"v-if", "v-show", "v-model", "v-text", ":value", ":data", ":title", ":disabled", ":class", "v-bind:value", "v-bind:data", "v-bind:title"}:
                self._read(val, key, tag, target, line)
        if tag not in {"input", "img", "br", "hr", "meta", "link"}:
            self.stack.append((tag, target))

    def handle_startendtag(self, tag, attrs):
        before = len(self.stack)
        self.handle_starttag(tag, attrs)
        if len(self.stack) > before:
            self.stack.pop()

    def handle_endtag(self, tag):
        for i in range(len(self.stack)-1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        tag, target = self.stack[-1] if self.stack else ("template", None)
        line = self.offset + self.getpos()[0]
        for m in re.finditer(r"\{\{([^{}]{1,160})\}\}", data):
            self._read(m[1], "interpolation", tag, target, line+data[:m.start()].count("\n"))


def _template_bindings(index: SourceIndex, ref: Symbol, writes: list[dict]) -> list[dict]:
    if not ref.path.endswith(".vue"):
        return []
    text = index.texts[ref.path]
    start = re.search(r"(?is)<template\b[^>]*>", text)
    end = text.lower().rfind("</template>")
    if not start or end < start.end():
        return []
    roots = {w["field"].split(".")[0] for w in writes}
    parser = _TemplateReads(text[:start.end()].count("\n"), roots)
    try:
        parser.feed(text[start.end():end]); parser.close()
    except (ValueError, RecursionError):
        return []
    rows = [row for row in parser.rows if row["field"].split(".")[0] not in parser.shadowed]
    # Vue unwraps the root ref in templates: a script ref.value snapshot read
    # is a candidate for root or member use in the template. For a deeper
    # property write require that precise member, not another sibling field.
    def matches(row):
        for w in writes:
            parts = w["field"].split(".")
            base = ".".join([parts[0], *parts[2:]]) if len(parts)>1 and parts[1]=="value" else w["field"]
            if row["field"] == base or row["field"].startswith(base+"."):
                return True
        return False
    return [row for row in rows if matches(row)][:12]


def _template_entry_sites(index: SourceIndex, ref: Symbol) -> list[dict]:
    if not ref.path.endswith(".vue") or ref.parent!="<module>" or not _safe_name(ref.symbol):
        return []
    text=index.texts[ref.path]
    # Script setup is required: Options API, dynamic template resolution,
    # multiple script blocks, scoped alias ambiguity are deliberately unknown.
    scripts=list(re.finditer(r"(?is)<script\b([^>]*)>.*?</script\s*>",text))
    if len(scripts)!=1 or not re.search(r"\bsetup(?:\s|$)",scripts[0][1],re.I):
        return []
    start=re.search(r"(?is)<template\b[^>]*>",text)
    end=text.lower().rfind("</template>")
    if not start or end<start.end() or (start.start()<scripts[0].end() and end>scripts[0].start()):
        return []
    if len([r for r in index.symbols.values() if r.path==ref.path and r.symbol==ref.symbol and r.parent=="<module>"])!=1:
        return []
    parser=_TemplateReads(text[:start.end()].count("\n"),set())
    try:parser.feed(text[start.end():end]);parser.close()
    except (ValueError,RecursionError):return []
    if ref.symbol in parser.shadowed:return []
    return [a for a in parser.actions if a["handler"]==ref.symbol and a["repeatable"]]

def _site_ok(index: SourceIndex, ref: Symbol, line: Any) -> bool:
    return type(line) is int and ref.start_line <= line <= ref.end_line and ref.path in index.source_file_hashes


def _source_payload(index: SourceIndex, ref: Symbol) -> dict:
    lines = index.snippet(ref).split("\n")
    selected = [{"line": ref.start_line+i, "text": v[:1200], "truncated": len(v)>1200}
                for i, v in enumerate(lines[:40])]
    return {"ref_id": ref.ref_id, "project_id": index.project_id, "revision": index.revision,
            "path": ref.path, "symbol": ref.symbol, "start_line": ref.start_line, "end_line": ref.end_line,
            "source_file_sha256": index.source_file_hashes[ref.path], "snippet_hash": ref.snippet_hash,
            "evidence_kind": "VERIFIED_SOURCE", "snapshot_bytes_verified": True, "lines": selected,
            "excerpt_truncated": len(lines)>40 or any(row["truncated"] for row in selected)}


def _paths(index: SourceIndex, ref: Symbol, row: dict, graph, impact: dict) -> list[dict]:
    anchor=usage(index, ref.ref_id, row["capture"]["line"])
    changed={**anchor, "kind":"parameter", "name":row["capture"]["local"]}
    steps=[]
    def step(kind, line, *, fields=None, site=None):
        use=site or usage(index, ref.ref_id,line)
        e={"edge_id":stable_id("syntax", index.project_id,index.revision,ref.ref_id,kind,line,fields or {}),
           "kind":kind,"usage":use,"basis":"verified_static_syntax","confidence":"direct_static_candidate"}
        if fields:e.update(fields)
        return e
    steps.append(step("captured_shared_identity", row["capture"]["line"], fields={"parameter":row["capture"]["local"], "shared_read":row["capture"]["current"]}))
    for call in row["calls"][:12]:
        resolved=[]
        resolved_ids=set()
        for edge in graph.call_edges:
            if edge["from_ref_id"]!=ref.ref_id or edge["line"]!=call["line"] or edge.get("ambiguous"):
                continue
            if edge.get("call_name")!=call["callee"]:
                continue
            if edge["to_ref_id"] in index.symbols:
                resolved.append(usage(index,edge["to_ref_id"]))
                resolved_ids.add(edge["to_ref_id"])
        http=[]
        for edge in graph.http_edges:
            if edge.get("ambiguous"):continue
            if (edge["from_ref_id"]==ref.ref_id and edge["line"]==call["line"] and call["callee"] in {"fetch","window.fetch","globalThis.fetch"}) or edge["from_ref_id"] in resolved_ids:
                http.append({"edge_id":edge["edge_id"],"method":edge.get("method"),"route_pattern":edge.get("route_pattern"),
                             "handler":usage(index,edge["to_ref_id"]),
                             "request_field_bindings":edge.get("request_field_bindings",[]),
                             "response_field_bindings":edge.get("response_field_bindings",[]),"candidate_only":True})
        steps.append(step("awaited_argument_candidate",call["line"],fields={
            "callee":call["callee"],"column":call.get("column"),"parameter":row["capture"]["local"],"argument_positions":call["argument_positions"],
            "resolved_static_callees":resolved[:3],"static_http_candidates":http[:4],"actual_http_contract_verified":False}))
    for write in row["writes"]:
        steps.append(step("shared_state_write_candidate",write["line"],fields={
            "shared_field":write["field"],"column":write.get("column"),"identity_guard":write["identity_guard"],"sequence_guard":write["sequence_guard"]}))
    bindings=_template_bindings(index,ref,row["writes"])
    paths=[]
    for binding in bindings or [None]:
        chain=list(steps)
        if binding:
            endpoint={"path":ref.path,"line":binding["line"],"symbol":None,"ref_id":None,
                      "source_file_sha256":index.source_file_hashes[ref.path]}
            target=binding["target_id"] or f'{binding["tag"]}:{binding["binding"]}:{binding["field"]}'
            chain.append(step("template_state_read_candidate",binding["line"],site=endpoint,fields={"shared_field":binding["field"],"template_tag":binding["tag"],"binding":binding["binding"]}))
            behavior={"kind":"page_function","target_id":target,
                      "description":"该页面绑定读取这个共享状态；若迟到写入发生，可能改变显示。尚未实测该行为。"}
            unknown=None
        else:
            endpoint=usage(index,ref.ref_id,row["writes"][0]["line"])
            target=None;behavior={"kind":"unknown","target_id":None,"description":"识别到共享状态写入，页面消费或实际影响尚未核实。"}
            unknown="未唯一绑定页面消费；未知不表示无影响。"
        ids=[e["edge_id"] for e in chain]
        paths.append({"id":stable_id("v6_impact",index.project_id,index.revision,ref.ref_id,row["rule_id"],ids),
                      "project_id":index.project_id,"revision":index.revision,"changed_object":changed,
                      "relation":{"kind":"async_shared_state_candidate","relationship":"indirect","steps":chain},
                      "usage":endpoint,"behavior":behavior,
                      "regression_case_versions":{},"regression_scope":"unmapped","basis":"verified_static_syntax",
                      "confidence":"indirect_static_candidate","edge_ids":ids,"unknown_reason":unknown,
                      "candidate_only":True,"runtime_execution_confirmed":False})
    unique={p["id"]:p for p in paths+impact.get("impact_paths",[])}
    return list(unique.values())[:_MAX_PATHS]


def _convert_finding(index: SourceIndex, graph, ref: Symbol, row: dict, cases: list[dict], service_prefix: str) -> dict | None:
    capture=row.get("capture",{})
    if not _safe_name(capture.get("local")) or not _safe_name(capture.get("current")) or not _site_ok(index,ref,capture.get("line")):
        return None
    if not _site_ok(index,ref,row.get("await_line")):
        return None
    calls=[c for c in row.get("calls",[]) if isinstance(c,dict) and _safe_name(c.get("callee")) and _site_ok(index,ref,c.get("line")) and
           isinstance(c.get("argument_positions"),list) and all(type(p) is int and 0<=p<30 for p in c["argument_positions"])]
    writes=[w for w in row.get("writes",[]) if isinstance(w,dict) and _safe_name(w.get("field")) and _site_ok(index,ref,w.get("line")) and
            type(w.get("identity_guard")) is bool and type(w.get("sequence_guard")) is bool]
    if not calls or not writes:
        return None
    entries=[e for e in row.get("entry_sites",[]) if isinstance(e,dict) and type(e.get("line")) is int and
             1<=e["line"]<=len(index.texts[ref.path].splitlines()) and e.get("kind") in {"timer_candidate","call_site"}]
    if row.get("entry_binding_known") is not True:
        return None
    action=[a for a in index.action_bindings if a.get("handler_ref_id")==ref.ref_id and a.get("candidate_only")]
    template_entries=_template_entry_sites(index,ref)
    if ref.path.endswith(".vue"):
        # Existing static index registrations with a script owner are separate
        # AST facts. Template-only registrations must agree with the stricter
        # exact, non-shadowed binding before counting toward repeatability.
        action=[a for a in action if a.get("declaration_ref_id") or any(
            e["line"]==a["declaration_line"] and e["event"]==a["event"] for e in template_entries)]
    # The fixed parser and the actual template are distinct static entry
    # evidence, not runtime invocations. A DOM id is unnecessary to prove a
    # directly bound template event; it is required by existing regression
    # case binding, which is unchanged.
    entries.extend(template_entries)
    if (len({(e["line"],e.get("column"),e["kind"]) for e in entries})<2
        and not any(e["kind"] in {"timer_candidate","template_event_candidate"} for e in entries)
        and not action):
        return None
    rid=row.get("rule_id")
    if rid not in _RULES:
        return None
    title,severity,reason,recommendation=_RULES[rid]
    row={**row,"capture":capture,"calls":calls,"writes":writes}
    impact=build_impact(index,{},cases,[ref],[],kind="predicted_candidate",candidates=[],graph=graph,service_prefix=service_prefix)
    path_rows=_paths(index,ref,row,graph,impact)
    group=stable_id("source_group",index.project_id,index.revision,ref.ref_id,"async-latest-write")
    current_parts=capture["current"].split(".")
    example_current=current_parts[0]+"".join("?."+p for p in current_parts[1:])
    example_preview=("// 逻辑示意：命名须按当前作用域人工核对，并非可应用补丁。\n"
                     "// 在函数外维护递增的请求代次：\nlet reviewLatestRequest = 0\n"
                     "// 捕获对象键后、等待读取前：\nconst reviewRequestVersion = ++reviewLatestRequest\n"
                     "// 成功和失败更新共享状态前分别检查：\n"
                     f"if (reviewRequestVersion !== reviewLatestRequest || {example_current} !== {capture['local']}) return")
    impact_features=len({p.get("behavior",{}).get("target_id") for p in path_rows if p.get("behavior",{}).get("target_id")})
    return {"id":stable_id("source_review",index.project_id,index.revision,ref.ref_id,rid),"group_id":group,
            "project_id":index.project_id,"revision":index.revision,"title":title,"rule_id":rid,"severity":severity,
            "evidence_kind":"STATIC_HYPOTHESIS","confirmed_defect":False,"runtime_execution_confirmed":False,
            "source":_source_payload(index,ref),"reason":reason,
            "ranking":{"evidence_strength":"VERIFIED_STATIC_SYNTAX","related_static_feature_count":impact_features,
                       "repeatable_entry_candidate_count":len(entries)+len(action)},
            "hypothesis_conditions":["至少两次读取针对相同或不同对象且尚未完成。","旧响应在较新响应之后到达；真实取消、串行化和部署行为需要核验。"],
            "structural_facts":{"captured_parameter":capture,"await_line":row["await_line"],"call_candidates":calls,
                                "shared_writes":writes,"entry_sites":entries,"static_action_ids":[a["binding_id"] for a in action]},
            "recommendation":{"kind":"MANUAL_MINIMAL_CHANGE","target_lines":sorted({capture["line"],row["await_line"],*[w["line"] for w in writes]}),
                              "description":recommendation,
                              "preview":example_preview,"preview_language":"typescript","preview_is_patch":False,
                              "predicted_before_behavior":"若旧请求在较新请求后到达，当前页面的结果或错误可能被旧信息覆盖；尚未观察。",
                              "expected_effect":"预计仅允许当前对象最新一次有效读取更新状态；当前请求自身的错误仍应可见，必须由实际回归确认。",
                              "limitations":["保留原接口参数及正常错误处理；同一对象跨 WebSocket、轮询与 HTTP 的状态优先级仍需核实。","没有自动补丁、执行或真实修复证据。"],
                              "auto_apply":False,"auto_execute":False},
            "impact_paths":path_rows,"regression_suggestions":{
                "precise_case_versions":impact["exact_regression_case_versions"],"expanded_case_versions":impact["expanded_or_ambiguous_case_versions"],
                "draft_explorations":["不同对象：旧读取的成功或错误在新读取后到达；核对仍显示新对象。","同一对象：旧读取最后到达；检查最新结果与当前请求的真实报错是否保留。","正常顺序与无关功能作对照；若另有轮询或推送，独立核验事件时序。"],
                "oracle_status":"NEEDS_USER_APPROVAL","auto_execute":False},
            "limitations":["仅核验固定源码语法、使用点及静态候选；未观察实际调用、用户操作、运行截图、数据库写入或业务根因。",
                           "未核实生产部署对应此快照；真实运行前须独立核实授权及目标版本。"],
            "screenshot_status":"NOT_OBSERVED","model_calls":0,"auto_apply":False}


def review_index(index: SourceIndex, manifest: dict, selected_paths: set[str], *, scope: str="all",
                 source_ref_ids: set[str] | None=None, cases: list[dict] | None=None) -> dict:
    """Internal pure inspection entrypoint over authorized already verified bytes."""
    all_rows=[row for row in manifest.get("files",[]) if isinstance(row,dict) and _canonical(row.get("path"))]
    inventory={row["path"]:row for row in all_rows}
    selected=set(selected_paths)&inventory.keys()
    excluded=[{"path":p,"reason":_excluded(p)} for p in sorted(selected) if _excluded(p)]
    eligible=selected-{row["path"] for row in excluded}
    items,omitted=_script_inputs(index,eligible)
    by_key={i["key"]:i for i in items}
    parsed,parser_error=_parse_scripts(items)
    graph=build_dependency_graph(index)
    # Feature/text scopes refer to exact inventory-selected source IDs. Never
    # promote a graph neighbor into another finding outside that chosen scope;
    # graph neighbors are shown only as related static impact candidates.
    restrict=(set(source_ref_ids)&index.symbols.keys()) if source_ref_ids is not None else None
    keys_seen=set();findings=[];unknowns=[];examined=0;scanned=set();conversion_budget=60
    if parser_error:unknowns.append(parser_error)
    if source_ref_ids is not None and not restrict:
        unknowns.append({"reason":"FEATURE_SCOPE_NO_VERIFIED_REFERENCE","detail":"所选功能没有唯一的已核验源码引用，不扩大扫描到无关功能。"})
    if index.limitations:
        unknowns.append({"reason":"SOURCE_INDEX_PARTIAL","detail":"源码索引存在明确限制；关系和覆盖不完整。","limits":list(index.limitations[:12])})
    if graph.unknowns:
        unknowns.append({"reason":"DEPENDENCY_GRAPH_PARTIAL","detail":"部分静态依赖待核实。","limits":list(graph.unknowns[:12])})
    approved=[c for c in cases or [] if c.get("project_id")==index.project_id and c.get("review_state")=="approved" and
              type(c.get("case_version")) is int and c["case_version"]>0]
    prefix=(manifest.get("service") or {}).get("path_prefix","/")
    for packet in parsed:
        if not isinstance(packet,dict):continue
        item=by_key.get(packet.get("key"))
        if not item or packet["key"] in keys_seen:continue
        keys_seen.add(packet["key"]);path=item["path"]
        flags=[f for f in packet.get("unknowns",[]) if f in _UNKNOWN_LABELS]
        for flag in flags:
            if len(unknowns)<100:unknowns.append({"path":path,"reason":flag,"detail":_UNKNOWN_LABELS[flag]})
        if any(f in {"SYNTAX_ERRORS","SYNTAX_BUDGET_OR_PARSER_FAILURE"} for f in flags):
            omitted.append({"path":path,"reason":"PARSER_PARTIAL_OR_INVALID"});continue
        scanned.add(path);examined+=max(0,min(1200,packet.get("examined",0))) if type(packet.get("examined")) is int else 0
        for row in packet.get("findings",[]):
            if not isinstance(row,dict):continue
            refs=[ref for ref in index.symbols.values() if ref.path==path and ref.symbol==row.get("symbol") and
                  ref.start_line==row.get("start_line") and ref.end_line==row.get("end_line") and ref.parse_quality=="static"]
            if len(refs)!=1 or digest(index.snippet(refs[0]))!=refs[0].snippet_hash:
                unknowns.append({"path":path,"reason":"SOURCE_SYMBOL_NOT_UNIQUE","detail":"未唯一绑定已核验源码符号，省略此疑点。"});continue
            ref=refs[0]
            if restrict is not None and ref.ref_id not in restrict:
                continue
            if conversion_budget<=0:
                if "FINDING_OUTPUT_BUDGET" not in unknowns:unknowns.append("FINDING_OUTPUT_BUDGET")
                continue
            conversion_budget-=1
            found=_convert_finding(index,graph,ref,row,approved,prefix)
            if found:findings.append(found)
            else:unknowns.append({"path":path,"reason":"REENTRY_OR_BINDING_UNKNOWN","detail":"未取得明确重复入口或源码关系，未输出猜测。"})
    omitted.extend({"path":i["path"],"reason":"PARSER_UNAVAILABLE_OR_BUDGET"} for i in items if i["key"] not in keys_seen)
    unique={f["id"]:f for f in findings}
    ordered=sorted(unique.values(),key=lambda f:(f["severity"]!="HIGH",-f["ranking"]["related_static_feature_count"],
        -f["ranking"]["repeatable_entry_candidate_count"],f["source"]["path"],f["source"]["start_line"],f["rule_id"]))
    if len(ordered)>_MAX_FINDINGS:
        unknowns.append("FINDING_OUTPUT_BUDGET")
    final=ordered[:_MAX_FINDINGS]
    groups={}
    for f in final:
        g=groups.setdefault(f["group_id"],{"id":f["group_id"],"primary_finding_id":f["id"],"finding_ids":[],"basis":"shared_static_function_candidate"})
        g["finding_ids"].append(f["id"])
    omitted=excluded+omitted
    no_source=not eligible
    unsupported=not items or not scanned
    status="UNSUPPORTED" if no_source or unsupported or (source_ref_ids is not None and not restrict) else "PARTIAL" if omitted or unknowns or len(ordered)>_MAX_FINDINGS else "COMPLETE"
    return {"schema":SCHEMA,"project_id":index.project_id,"revision":index.revision,"scope":scope,
            "content_digest":manifest.get("content_digest"),"status":status,"ruleset":RULESET,
            "findings":final,"groups":list(groups.values()),"top_three_ids":[g["primary_finding_id"] for g in list(groups.values())[:3]],
            "coverage":{"inventory_file_count":len(inventory),"selected_file_count":len(selected),
                        "eligible_source_file_count":len(eligible),"indexed_source_file_count":len(eligible&index.texts.keys()),
                        "async_supported_script_count":len(items),"scanned_file_count":len(scanned),"examined_async_functions":examined,
                        "finding_count":len(final),"omitted_file_count":len(omitted),"omitted_files":omitted[:_MAX_OMITTED],
                        "omitted_truncated":len(omitted)>_MAX_OMITTED,"scan_complete_for_rules":status=="COMPLETE",
                        "runtime_coverage_confirmed":False},
            "unknowns":unknowns[:120],"limitations":["仅有限的 JS/TS/Vue 异步对象键及共享状态规则；Python/其他工程仅保留已有静态图能力，不宣称已完成全部安全检查。",
                        "无源码 EXE、服务登记或不支持的源语言不会生成虚假源码/行号。没有疑点不等于通过。",
                        "静态关系和预测不是运行事实或根因；没有实测截图，不自动运行、改代码或调用模型。"],
            "evidence_kind":"STATIC_HYPOTHESIS","model_calls":0,"auto_apply":False,"target_execution":False}


def review_source(project_id: str, revision: str, scope: str="all") -> dict:
    """Read-only service entry; the public API wrapper/auth belongs to 00."""
    from . import v2_projects,v2_cases
    from .v6_feature_tree import resolve_feature_scope
    from .v2_common import error
    manifest=v2_projects.get_revision(project_id,revision)
    if not isinstance(scope,str) or not 0<len(scope)<=600:
        error(422,"INVALID_SOURCE_REVIEW_SCOPE","扫描范围无效。")
    resolved=resolve_feature_scope(project_id,revision,scope)
    rows=[row for row in manifest.get("files",[]) if isinstance(row,dict) and _canonical(row.get("path"))]
    available={r["path"] for r in rows}
    selected=resolved.get("paths")
    if not isinstance(selected,list) or any(not _canonical(p) or p not in available for p in selected):
        error(409,"FEATURE_SCOPE_MISMATCH","功能树与固定源码快照不一致。")
    if scope=="all":
        selected=sorted(available)
    selected_set=set(selected)
    snapshot=v2_projects.snapshot_root(project_id,revision)
    eligible=[r for r in rows if not _excluded(r["path"])]
    index=build_source_index(snapshot,{**manifest,"files":eligible})
    # Scope-selected source beyond the full index budget is reviewed alone,
    # with explicit graph incompleteness instead of silently returning no hits.
    focused=[r for r in eligible if r["path"] in selected_set]
    if scope!="all" and any(r["path"] not in index.texts for r in focused):
        index=build_source_index(snapshot,{**manifest,"files":focused})
    ref_ids=resolved.get("source_ref_ids") if scope.startswith(("feature:","text:")) else None
    if ref_ids is not None:
        if not isinstance(ref_ids,list) or not all(isinstance(v,str) for v in ref_ids):
            error(409,"FEATURE_SCOPE_MISMATCH","功能树源码引用无效。")
        ref_ids=set(ref_ids)
    cases=v2_cases.list_cases(project_id)
    result=review_index(index,manifest,selected_set,scope=scope,source_ref_ids=ref_ids,cases=cases)
    result["feature_id"]=resolved.get("feature_id")
    return result
