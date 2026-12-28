"""Read-only, bounded source indexing for immutable project snapshots.

Never imports the inspected project. Python uses ast; JS/TS uses the platform's
already installed TypeScript compiler solely as a syntax parser (no project
configuration, plugins, type checker, dependency resolution or evaluation).
"""
from __future__ import annotations

import ast
from collections import OrderedDict, defaultdict
from dataclasses import dataclass, field
from hashlib import sha256
from html.parser import HTMLParser
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import shutil
import subprocess
from threading import Lock
from typing import Any

MAX_SOURCE_FILES = 160
MAX_SOURCE_BYTES = 2 * 1024 * 1024
MAX_FILE_BYTES = 384 * 1024
MAX_SYMBOLS = 1200
MAX_CALLS = 6000
PARSER_VERSION = "source-index-v7-parameter-impact-20261227-file-transport"
_SOURCE_EXTS = {".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".html", ".htm", ".vue"}
_JS_EXTS = {".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx"}
_CACHE: OrderedDict[tuple, "SourceIndex"] = OrderedDict()
_CACHE_LOCK = Lock()


def digest(value: str) -> str:
    return sha256(value.encode("utf-8")).hexdigest()


def stable_id(prefix: str, *fields: Any) -> str:
    return prefix + "_" + digest(json.dumps(fields, ensure_ascii=False, sort_keys=True, default=str))[:32]


def safe_source_path(root: Path, name: str) -> Path:
    """Accept only listed canonical relative paths, without links or traversal."""
    if not isinstance(name, str) or not name or len(name) > 520 or "\\" in name or ":" in name:
        raise ValueError("not a canonical relative path")
    relative = PurePosixPath(name)
    if relative.is_absolute() or relative.as_posix() != name or any(p in {".", ".."} for p in relative.parts):
        raise ValueError("not a canonical relative path")
    root = root.resolve(strict=True)
    path = root
    for part in relative.parts:
        path = path / part
        if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
            raise ValueError("links cannot be indexed")
    if not path.resolve(strict=True).is_relative_to(root) or not path.is_file():
        raise ValueError("source path outside snapshot or not a file")
    return path


@dataclass
class Symbol:
    ref_id: str
    path: str
    symbol: str
    start_line: int
    end_line: int
    snippet_hash: str
    language: str
    local_name: str
    calls: list[dict] = field(default_factory=list)
    targets: set[str] = field(default_factory=set)
    exported: list[str] = field(default_factory=list)
    dynamic: bool = False
    parent: str | None = None
    parse_quality: str = "static"
    # Runtime cross-reference metadata remains separate from the original
    # call graph and never represents execution coverage.
    request_literals: list[dict] = field(default_factory=list)
    request_dynamic: bool = False
    dom_targets_raw: set[str] = field(default_factory=set)
    syntax_hints: dict = field(default_factory=dict)


@dataclass
class SourceIndex:
    project_id: str
    revision: str
    source_binding: str
    texts: dict[str, str]
    symbols: dict[str, Symbol]
    edges: list[dict]
    limitations: list[str]
    aliases: dict[str, set[str]]
    coverage_complete: bool
    module_edges: list[dict] = field(default_factory=list)
    express_metadata: dict[str, dict] = field(default_factory=dict)
    source_file_hashes: dict[str, str] = field(default_factory=dict)
    action_bindings: list[dict] = field(default_factory=list)

    def snippet(self, ref: Symbol) -> str:
        return "\n".join(self.texts[ref.path].splitlines()[ref.start_line - 1:ref.end_line])


class _Markup(HTMLParser):
    def __init__(self, vue_setup=False) -> None:
        super().__init__(convert_charrefs=True)
        self.vue_setup=vue_setup
        self.vue_handlers=[]
        self.aliases: dict[str, set[str]] = defaultdict(set)
        self.scripts: list[tuple[str, bool]] = []
        self.handlers: list[tuple[str, str, int, str]] = []
        self.page_targets: set[str] = set()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        test_id, element_id = attrs.get("data-testid"), attrs.get("id")
        targets = {value for value in (test_id, element_id) if isinstance(value, str) and len(value) <= 180}
        for target in targets:
            self.aliases[target].update(targets)
        self.page_targets.update(targets)
        if tag == "script" and isinstance(attrs.get("src"), str):
            self.scripts.append((attrs["src"], attrs.get("type") == "module"))
        for key, val in attrs.items():
            if self.vue_setup and isinstance(val,str):
                event=re.fullmatch(r"(?:@|v-on:)(click|change|input|submit)(?:\.prevent|\.stop)?",key)
                handler=re.fullmatch(r"\s*([A-Za-z_$][A-Za-z0-9_$]*)\s*(?:\(\s*\))?\s*",val)
                if event and handler:
                    self.vue_handlers.extend((target,handler[1],self.getpos()[0],event[1]) for target in targets)
            if key.startswith("on") and isinstance(val, str):
                match = re.fullmatch(r"\s*(?:return\s+)?([\w$]+)\s*\([^;]*\)\s*;?\s*", val)
                if match:
                    self.handlers.extend((target, match[1], self.getpos()[0], key[2:].lower()) for target in targets)

    handle_startendtag = handle_starttag


def _target_from_selector(value: str) -> str | None:
    if re.fullmatch(r"#[A-Za-z0-9_.:\-\u0080-\uffff]+", value):
        return value[1:]
    m = re.fullmatch(r'\[\s*data-testid\s*=\s*["\']?([^"\'\]\s]+)["\']?\s*\]', value)
    return m[1] if m else None


def _dotted(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value)
        return base + "." + node.attr if base else None
    return None


def _scan_python(path: str, text: str) -> dict:
    try:
        tree = ast.parse(text, filename=path)
    except (SyntaxError, ValueError, RecursionError):
        return {"symbols": [], "imports": [], "warnings": ["Python 语法无法解析：" + path]}
    rows = [{"name": "<module>", "local_name": "<module>", "start": 1,
             "end": max(1, len(text.splitlines())), "calls": [], "targets": [], "exported": [], "parent": None}]
    imports: list[dict] = []
    warnings: list[str] = []
    visit_count = 0
    call_count = 0

    def visit(node, current: dict, prefix: str = ""):
        nonlocal visit_count, call_count
        visit_count += 1
        if visit_count > 120000 or len(rows) >= MAX_SYMBOLS:
            if "Python 语法索引达到节点或符号预算。" not in warnings:
                warnings.append("Python 语法索引达到节点或符号预算。")
            return
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            name = prefix + node.name
            decorators = [getattr(dec, "lineno", node.lineno) for dec in node.decorator_list]
            row = {"name": name, "local_name": node.name,
                   "start": min([node.lineno, *decorators]), "end": node.end_lineno or node.lineno,
                   "calls": [], "targets": [], "exported": [node.name] if not prefix else [], "parent": current["name"]}
            for dec in node.decorator_list:
                if isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute) and dec.func.attr.lower() in {
                    "get", "post", "put", "patch", "delete", "head", "options", "websocket"
                } and dec.args and isinstance(dec.args[0], ast.Constant) and isinstance(dec.args[0].value, str):
                    row["targets"].append("route:" + dec.func.attr.upper() + ":" + dec.args[0].value)
            rows.append(row)
            for child in node.body:
                visit(child, row, name + ".")
            return
        if isinstance(node, ast.ClassDef):
            for child in node.body:
                visit(child, current, prefix + node.name + ".")
            return
        if isinstance(node, ast.ImportFrom):
            spec = "." * node.level + (node.module or "")
            imports.extend({"local": a.asname or a.name, "imported": a.name,
                            "spec": spec, "python": True, "line": node.lineno} for a in node.names if a.name != "*")
            if any(a.name == "*" for a in node.names):
                warnings.append("通配符导入解析不完整：" + path)
        elif isinstance(node, ast.Import):
            imports.extend({"local": a.asname or a.name.split(".")[0], "imported": "*",
                            "spec": a.name, "python": True, "line": node.lineno} for a in node.names)
        if isinstance(node, ast.Call):
            name = _dotted(node.func)
            if name:
                call_count += 1
                if call_count <= MAX_CALLS:
                    current["calls"].append({"name": name, "line": node.lineno})
                elif "Python 调用索引达到调用预算。" not in warnings:
                    warnings.append("Python 调用索引达到调用预算。")
            else:
                current["dynamic"] = True
        for child in ast.iter_child_nodes(node):
            visit(child, current, prefix)

    try:
        visit(tree, rows[0])
    except RecursionError:
        warnings.append("Python 语法索引深度超限。")
    return {"symbols": rows, "imports": imports, "warnings": warnings}


# Fixed script; only ts.createSourceFile parses JSON-supplied source text.
# The compiler path is selected from ShipReady's own installed dependencies.
_TS_SCAN_HASHES = {
    "6e0ca2c08be80319ba2edf5fb62e6dcfab7e6041b173309a68fc0bcd4d8d88fa",
    "0e76667dd7491f96ac1e10151ddd7fe779da29f81efa05f1d6c526d93a0f6e68",
}
_TS_SCAN_SIZES = {38681, 39333}


def _verified_ts_parser() -> Path | None:
    """Verify the fixed packaged syntax parser, never a project path.

    Exact LF/CRLF versions are separately pinned. This trusts the installed
    platform directory; it is not a guarantee against hostile local file
    swaps after verification.
    """
    directory = Path(__file__).resolve().parent
    parser = directory / "source_index_ts.cjs"
    try:
        if (parser.is_symlink() or (hasattr(parser, "is_junction") and parser.is_junction())
                or not parser.is_file() or parser.resolve(strict=True).parent != directory
                or parser.stat().st_size not in _TS_SCAN_SIZES):
            return None
        with parser.open("rb") as stream:
            raw = stream.read(max(_TS_SCAN_SIZES) + 1)
        if len(raw) not in _TS_SCAN_SIZES or sha256(raw).hexdigest() not in _TS_SCAN_HASHES:
            return None
        return parser
    except (OSError, ValueError):
        return None


def _scan_js(items: list[dict]) -> tuple[dict[str, dict], list[str]]:
    if not items:
        return {}, []
    node = shutil.which("node")
    compiler = Path(__file__).resolve().parent.parent / "frontend" / "node_modules" / "typescript" / "lib" / "typescript.js"
    if not node or not compiler.is_file():
        return {}, ["本机未找到平台已安装的 TypeScript 解析器，JS/TS 符号和调用图未验证。"]
    parser = _verified_ts_parser()
    if parser is None:
        return {}, ["平台固定 TypeScript 解析脚本缺失或摘要未核验，已省略 JS/TS 调用图。"]
    # Drop Node preload/plugin environment variables; no cwd or project config supplied.
    allowed = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "LANG"}
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    try:
        result = subprocess.run([node, str(parser), str(compiler)], input=json.dumps(items, ensure_ascii=False).encode("utf-8"),
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=20, env=env, cwd=compiler.parent,
                                check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if len(result.stdout) > 12 * 1024 * 1024:
            raise ValueError("parser output exceeded budget")
        data = json.loads(result.stdout)
        return {row["key"]: row for row in data}, []
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return {}, ["TypeScript 语法解析器不可用或达到预算，已省略 JS/TS 调用图。"]



def _module_candidates(path: str, spec: str, is_python: bool, names: set[str]) -> list[str]:
    if not spec or len(spec) > 320 or "\\" in spec or ":" in spec or "\x00" in spec:
        return []
    dirname = posixpath.dirname(path)
    if is_python:
        leading = len(spec) - len(spec.lstrip("."))
        module = spec[leading:].replace(".", "/")
        directory = dirname
        for _ in range(max(0, leading - 1)):
            directory = posixpath.dirname(directory)
        base = posixpath.join(directory if leading else "", module)
        candidates = [base + ".py", posixpath.join(base, "__init__.py")]
        # \`import pkg.mod\` and src-layout packages are only resolved if unique.
        if not leading:
            candidates += [name for name in names if name.endswith("/" + base + ".py")]
    else:
        if not spec.startswith((".", "/")) or spec.startswith("//") or "?" in spec or "#" in spec:
            return []
        base = posixpath.normpath(spec.lstrip("/") if spec.startswith("/") else posixpath.join(dirname, spec))
        candidates = [base] + [base + ext for ext in sorted(_JS_EXTS)] + [posixpath.join(base, "index" + ext) for ext in sorted(_JS_EXTS)]
        # TS projects often use .js import specifiers for .ts source.
        suffix = PurePosixPath(base).suffix
        if suffix in {".js", ".mjs", ".cjs"}:
            candidates += [base[:-len(suffix)] + ext for ext in (".ts", ".tsx")]
    found = sorted(set(candidates) & names)
    return found


def _files_from_manifest(root: Path, manifest: dict) -> tuple[dict[str, str], list[str], tuple]:
    texts: dict[str, str] = {}
    warnings: list[str] = []
    fingerprint = []
    total = 0
    seen: set[str] = set()
    file_rows = manifest.get("files", [])
    if not isinstance(file_rows, list):
        return {}, ["缺少源码清单。"], ()
    for row in sorted((r for r in file_rows if isinstance(r, dict)), key=lambda r: str(r.get("path", ""))):
        name = row.get("path")
        if not isinstance(name, str):
            warnings.append("源码清单路径无效，已省略。")
            continue
        if PurePosixPath(name).suffix.lower() not in _SOURCE_EXTS:
            continue
        expected = row.get("sha256")
        size = row.get("size")
        if name in seen:
            warnings.append("源码清单路径重复：" + name)
            continue
        seen.add(name)
        if len(texts) >= MAX_SOURCE_FILES or total >= MAX_SOURCE_BYTES:
            warnings.append("源码索引超过文件数或字节预算，覆盖不完整。")
            break
        if not isinstance(size, int) or size < 0 or size > MAX_FILE_BYTES or size + total > MAX_SOURCE_BYTES:
            warnings.append("源码文件超过索引字节预算：" + name)
            continue
        if not isinstance(expected, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", expected):
            warnings.append("源码清单缺少 SHA-256：" + name)
            continue
        try:
            path = safe_source_path(root, name)
            with path.open("rb") as fh:
                content = fh.read(size + 1)
            if len(content) != size or sha256(content).hexdigest() != expected.lower():
                warnings.append("快照摘要不匹配：" + name)
                continue
            text = content.decode("utf-8-sig", errors="strict")
        except (OSError, ValueError, UnicodeError):
            warnings.append("无法安全读取 UTF-8 源码：" + name)
            continue
        total += len(content)
        texts[name] = text
        fingerprint.append((name, expected.lower(), len(content)))
    return texts, list(dict.fromkeys(warnings)), tuple(fingerprint)


def _make_symbol(project_id: str, revision: str, path: str, text: str, row: dict, language: str) -> Symbol | None:
    lines = text.splitlines()
    start, end = row.get("start"), row.get("end")
    if not isinstance(start, int) or not isinstance(end, int) or not 1 <= start <= end <= len(lines):
        return None
    snippet = "\n".join(lines[start - 1:end])
    name = row.get("name")
    if not isinstance(name, str) or not name or len(name) > 240:
        return None
    h = digest(snippet)
    return Symbol(stable_id("src", project_id, revision, path, name, start, end, h), path, name, start, end, h, language,
                  str(row.get("local_name") or name), list(row.get("calls") or [])[:MAX_CALLS], set(row.get("targets") or []),
                  list(dict.fromkeys(row.get("exported") or [])), bool(row.get("dynamic")), row.get("parent"),
                  str(row.get("parse_quality") or "static"), list(row.get("request_literals") or [])[:120],
                  bool(row.get("request_dynamic")), set(row.get("targets") or []), dict(row.get("syntax_hints") or {}))


def build_source_index(root: Path, manifest: dict) -> SourceIndex:
    """Verify immutable bytes then build/cache parser output scoped to snapshot."""
    project_id, revision = str(manifest["project_id"]), str(manifest["revision"])
    binding = str(manifest.get("source_binding", "unverified"))
    root = Path(root)
    texts, warnings, fingerprint = _files_from_manifest(root, manifest)
    try:
        parser_stamp = (Path(__file__).resolve().parent.parent / "frontend/node_modules/typescript/lib/typescript.js").stat().st_mtime_ns
    except OSError:
        parser_stamp = None
    key = (str(root.resolve()), project_id, revision, binding, PARSER_VERSION, parser_stamp, _verified_ts_parser() is not None, fingerprint, tuple(warnings))
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
        if cached is not None:
            _CACHE.move_to_end(key)
            return cached

    records: list[tuple[str, str, dict]] = []
    js: list[dict] = []
    markup: dict[str, _Markup] = {}
    aliases: dict[str, set[str]] = defaultdict(set)
    for name, txt in texts.items():
        ext = PurePosixPath(name).suffix.lower()
        if not txt.strip():
            continue
        if ext == ".py":
            records.append((name, "python", _scan_python(name, txt)))
        elif ext in _JS_EXTS:
            if ext in {".jsx", ".tsx"}:
                warnings.append("JSX/TSX 符号已尽可能索引，但组件模板及运行绑定覆盖不完整：" + name)
            if any(part in {"dist", "build"} for part in PurePosixPath(name).parts[:-1]):
                warnings.append("构建产物仅引用当前快照中的文件行号；未核实原始 source map：" + name)
            if max(map(len, txt.splitlines() or [""])) > 16000:
                warnings.append("压缩或生成文件未进行精确索引（缺少已核实的 source map）：" + name)
                continue
            js.append({"key": name, "path": name, "ext": ext, "text": txt, "offset": 0})
        elif ext in {".html", ".htm", ".vue"}:
            html = _Markup(vue_setup=ext==".vue" and len(re.findall(r"(?is)<script\b[^>]*\bsetup(?:\s|>)",txt))==1)
            try:
                html.feed(txt)
            except (ValueError, RecursionError):
                warnings.append("HTML 绑定无法解析：" + name)
            markup[name] = html
            for target, equivalent in html.aliases.items():
                aliases[target].update(equivalent)
            if ext == ".vue":
                warnings.append("已尽可能索引 Vue script 块，但 SFC 模板与编译 source map 覆盖不完整：" + name)
            for number, match in enumerate(re.finditer(r"(?is)<script\b([^>]*)>(.*?)</script\s*>", txt)):
                attrs, script = match.groups()
                if re.search(r"\bsrc\s*=", attrs, flags=re.I) or not script.strip():
                    continue
                type_match = re.search(r'\btype\s*=\s*["\']([^"\']+)["\']', attrs, flags=re.I)
                if type_match and type_match[1].lower() not in {"module", "text/javascript", "application/javascript"}:
                    continue
                lang = ".ts" if re.search(r'\blang\s*=\s*["\']ts["\']', attrs, flags=re.I) else ".js"
                js.append({"key": name + "::" + str(number), "path": name, "ext": lang, "text": script,
                           "offset": txt[:match.start(2)].count("\n")})

    parse_js, js_warnings = _scan_js(js)
    warnings.extend(js_warnings)
    for item in js:
        if item["key"] in parse_js:
            record = parse_js[item["key"]]
            records.append((item["path"], "typescript" if item["ext"] in {".ts", ".tsx"} else "javascript", record))

    symbols: dict[str, Symbol] = {}
    imports_by_file: dict[str, list[dict]] = defaultdict(list)
    express_metadata: dict[str, dict] = {}
    js_binding_metadata: dict[str, dict] = {}
    action_metadata: list[tuple[str, dict]] = []
    html_actions: list[tuple[str, int, str, str, str]] = []
    call_budget = MAX_CALLS
    for path, language, record in records:
        parse_bad = any("syntax" in str(w).lower() for w in record.get("warnings", []))
        for warning in record.get("warnings", []):
            warnings.append(path + ": " + str(warning))
        imports_by_file[path].extend(record.get("imports", []))
        if not parse_bad:
            action_metadata.extend((path, action) for action in record.get("actions", []))
        js_meta=record.get("js_bindings")
        if not parse_bad and path not in markup and isinstance(js_meta,dict):
            js_binding_metadata[path]=js_meta
        meta = record.get("express")
        if not parse_bad and path not in markup and meta and any(meta.get(k) for k in ("containers", "imports", "exports")):
            express_metadata[path] = meta
            imports_by_file[path].extend(dict(binding) for binding in meta["imports"])
            for exported in meta["exports"]:
                matches=[row for row in record.get("symbols",[]) if row.get("name")==exported["local"] and
                         row.get("parent")=="<module>"]
                if len(matches)==1:
                    matches[0].setdefault("exported",[]).append(exported["exported"])
        for row in record.get("symbols", []):
            if len(symbols) >= MAX_SYMBOLS:
                warnings.append("源码索引符号预算超限。")
                break
            if parse_bad:
                row["parse_quality"] = "heuristic"
            symbol = _make_symbol(project_id, revision, path, texts[path], row, language)
            if symbol is None:
                continue
            if len(symbol.calls) > call_budget:
                symbol.calls = symbol.calls[:max(call_budget, 0)]
                warnings.append("源码调用边索引预算超限。")
            call_budget -= len(symbol.calls)
            symbols[symbol.ref_id] = symbol

    # Classic scripts in the same HTML document can share the global namespace.
    # ES modules cannot; imported names are resolved only via explicit imports.
    script_peers: dict[str, set[str]] = defaultdict(set)
    for page, html in markup.items():
        global_scripts = {page}
        for spec, module in html.scripts:
            if not module:
                matches = _module_candidates(page, spec if spec.startswith((".", "/")) else "./" + spec, False, set(texts))
                if len(matches) == 1:
                    global_scripts.add(matches[0])
        for path in global_scripts:
            script_peers[path].update(global_scripts - {path})
        # Simple Vue script-setup bindings name a top-level function in the
        # same SFC. Options API, dynamic components and expressions remain unknown.
        for target,fn,event_line,event in html.vue_handlers[:200]:
            matches=[s for s in symbols.values() if s.path==page and s.symbol==fn and s.parent=="<module>" and s.parse_quality=="static"]
            if len(matches)==1:
                matches[0].targets.add(target);matches[0].dom_targets_raw.add(target)
                html_actions.append((page,event_line,target,event,matches[0].ref_id))
            else:warnings.append("Vue 模板事件处理符号未唯一绑定："+page)
        # A simple explicit inline handler names the target binding; do not parse/evaluate arbitrary expressions.
        for target, fn, event_line, event in html.handlers:
            matches = [s for s in symbols.values() if s.path in global_scripts and s.symbol == fn]
            if len(matches) == 1:
                matches[0].targets.add(target)
                matches[0].dom_targets_raw.add(target)
                if event in {"click","submit","change","input"}:
                    html_actions.append((page,event_line,target,event,matches[0].ref_id))
            elif matches:
                warnings.append("HTML 事件处理符号绑定存在歧义：" + page)

    by_path: dict[str, list[Symbol]] = defaultdict(list)
    for symbol in symbols.values():
        by_path[symbol.path].append(symbol)
        all_targets = set(symbol.targets)
        for target in tuple(all_targets):
            all_targets.update(aliases.get(target, set()))
        symbol.targets = all_targets

    def js_import_paths(path,name):
        parts=name.split(".")
        out=[]
        for binding in imports_by_file[path]:
            if binding.get("python") or binding.get("local")!=parts[0]:
                continue
            modules=_module_candidates(path,binding["spec"],False,set(by_path))
            if len(modules)!=1:
                continue
            exported=binding["imported"]
            if len(parts)>1:
                if exported not in {"*","cjs"}:continue
                exported=".".join(parts[1:])
            out.append((modules[0],exported))
        return list(dict.fromkeys(out))

    def js_export_targets(path,name,kind,trail=()):
        key=(path,name,kind)
        if len(trail)>=8 or key in trail:return []
        trail=trail+(key,)
        meta=js_binding_metadata.get(path,{})
        if kind=="class":
            found=[(path,c["name"]) for c in meta.get("classes",[]) if name in c["exported"]]
        else:
            found=[r.ref_id for r in by_path[path] if name in r.exported and r.parse_quality=="static"]
        for row in meta.get("reexports",[]):
            if row["exported"]!=name:continue
            modules=_module_candidates(path,row["spec"],False,set(by_path))
            if len(modules)==1:
                found.extend(js_export_targets(modules[0],row["imported"],kind,trail))
        for row in meta.get("local_exports",[]):
            if row["as"]==name:
                found.extend(js_local_targets(path,row["local"],kind,trail))
        return list(dict.fromkeys(found))

    def js_local_targets(path,name,kind,trail=()):
        key=(path,name,"local_"+kind)
        if len(trail)>=8 or key in trail:return []
        trail=trail+(key,)
        meta=js_binding_metadata.get(path,{})
        if kind=="class":
            found=[(path,c["name"]) for c in meta.get("classes",[]) if c["name"]==name]
        else:
            found=[r.ref_id for r in by_path[path] if r.symbol==name and r.parse_quality=="static"]
        for alias in meta.get("aliases",[]):
            if alias["local"]==name:
                found.extend(js_local_targets(path,alias["alias"],kind,trail))
        for dest,exported in js_import_paths(path,name):
            found.extend(js_export_targets(dest,exported,kind,trail))
        return list(dict.fromkeys(found))

    def js_instance(path,name,trail=()):
        key=(path,name)
        if len(trail)>=8 or key in trail:return []
        meta=js_binding_metadata.get(path,{})
        found=[]
        for row in meta.get("instances",[]):
            if row["local"]==name:
                found.extend(js_local_targets(path,row["ctor"],"class"))
        for alias in meta.get("aliases",[]):
            if alias["local"]==name:
                found.extend(js_instance(path,alias["alias"],trail+(key,)))
        return list(dict.fromkeys(found))

    def resolve(caller: Symbol, name: str) -> tuple[Symbol | None, str]:
        if not isinstance(name, str):
            return None, "direct_call"
        parts = name.split(".")
        if caller.language in {"javascript","typescript"}:
            # The same module variable can still be used by another function
            # when a single unrelated function shadows it with a parameter.
            # Scope-local declaration/parameter wins; do not guess a global.
            scoped=set(caller.syntax_hints.get("local_names",[]))
            if caller.syntax_hints.get("scope_unknown") is True:return None,"unresolved"
            if parts[0] in scoped and parts[0]!="this":
                nested=[r for r in by_path[caller.path] if len(parts)==1 and r.parent==caller.symbol and
                        r.local_name==name and r.parse_quality=="static"]
                if len(nested)==1:return nested[0],"direct_call"
                return None,"ambiguous" if len(nested)>1 else "unresolved"
            meta=js_binding_metadata.get(caller.path,{})
            classes=[]
            if len(parts)==2 and parts[0]!="this":
                classes=js_instance(caller.path,parts[0])
                if not classes:classes=js_local_targets(caller.path,parts[0],"class")
            elif len(parts)==3 and parts[0]=="this":
                cname=caller.symbol.split(".")[0]
                for f in meta.get("class_fields",[]):
                    if f["class_name"]==cname and f["field"]==parts[1]:
                        classes.extend(js_local_targets(caller.path,f["ctor"],"class"))
                classes=list(dict.fromkeys(classes))
            if classes:
                matches=[r for path,cls in classes for r in by_path[path] if r.symbol==cls+"."+parts[-1] and r.parse_quality=="static"]
                if len(classes)==1 and len(matches)==1:return matches[0],"constructed_receiver_call"
                return None,"ambiguous" if matches or len(classes)>1 else "unresolved"
            if any(a["local"]==name for a in meta.get("aliases",[])) or js_import_paths(caller.path,name):
                refs=js_local_targets(caller.path,name,"function")
                if len(refs)==1:return symbols[refs[0]],"import_alias_call"
                # Do not fall through to another same-named symbol when an
                # explicit import/alias could not be uniquely resolved.
                return None,"ambiguous" if refs else "unresolved_import"
        candidates: list[Symbol] = []
        same = by_path[caller.path]
        if len(parts) == 2 and parts[0] in {"this", "self", "cls"}:
            prefix = caller.symbol.rsplit(".", 1)[0] if "." in caller.symbol else ""
            candidates = [s for s in same if s.symbol == prefix + "." + parts[1]]
        elif len(parts) == 1:
            candidates = [s for s in same if s.symbol == name or (s.local_name == name and s.parent in {caller.symbol, caller.parent})]
        if len(candidates) == 1:
            return candidates[0], "direct_call"
        if len(candidates) > 1:
            return None, "ambiguous"
        imp = [i for i in imports_by_file[caller.path] if i.get("local") == parts[0]]
        if imp:
            found: list[Symbol] = []
            for binding in imp:
                modules = _module_candidates(caller.path, binding["spec"], bool(binding.get("python")), set(by_path))
                if len(modules) != 1:
                    continue
                imported = binding["imported"]
                if imported in {"*","cjs"} and len(parts) > 1:
                    imported = ".".join(parts[1:])
                elif len(parts) > 1:
                    continue
                found.extend(s for s in by_path[modules[0]]
                             if imported in s.exported or (binding.get("python") and s.symbol == imported))
            distinct = list({s.ref_id: s for s in found}.values())
            return (distinct[0], "import_call") if len(distinct) == 1 else (None, "ambiguous" if distinct else "unresolved_import")
        if len(parts) == 1:
            candidates = [s for peer in script_peers[caller.path] for s in by_path[peer] if s.symbol == name]
            if len(candidates) == 1:
                return candidates[0], "global_script_call"
            if len(candidates) > 1:
                return None, "ambiguous"
        return None, "unresolved"

    edges = []
    seen_edges: set[tuple] = set()
    for caller in symbols.values():
        if caller.parse_quality != "static":
            continue
        for call in caller.calls:
            callee, relation = resolve(caller, call.get("name", ""))
            if callee is None:
                if relation in {"ambiguous", "unresolved_import"}:
                    caller.dynamic = True
                continue
            if callee.parse_quality != "static":
                continue
            key_edge = (caller.ref_id, callee.ref_id, call.get("line"), relation)
            if key_edge in seen_edges:
                continue
            seen_edges.add(key_edge)
            edges.append({"edge_id": stable_id("edge", project_id, revision, *key_edge),
                          "from_ref_id": caller.ref_id, "to_ref_id": callee.ref_id,
                          "from_symbol": caller.symbol, "to_symbol": callee.symbol,
                          "relation": relation, "basis": "static", "path": caller.path, "line": call.get("line"),"call_name":call.get("name")})
    module_edges = []
    module_seen = set()
    for path in sorted(set(imports_by_file)|set(js_binding_metadata)):
        bindings=imports_by_file[path]
        from_modules = [s for s in by_path[path] if s.symbol == "<module>" and s.parse_quality == "static"]
        for item in [*bindings,*[{"spec":r["spec"],"line":r["line"]} for r in
                     js_binding_metadata.get(path,{}).get("reexports",[])]]:
            line = item.get("line")
            if type(line) is not int:
                continue
            origins = [s for s in from_modules if s.start_line <= line <= s.end_line]
            paths = _module_candidates(path, item["spec"], bool(item.get("python")), set(by_path))
            if len(paths) != 1 or len(origins) != 1:
                continue
            destination = [s for s in by_path[paths[0]] if s.symbol == "<module>" and s.parse_quality == "static"]
            if len(destination) != 1:
                continue
            origin, imported = origins[0], destination[0]
            key_edge = (origin.ref_id, imported.ref_id, line, "module_import")
            if key_edge in module_seen:
                continue
            module_seen.add(key_edge)
            module_edges.append({"edge_id": stable_id("edge", project_id, revision, *key_edge),
                "from_ref_id": origin.ref_id, "to_ref_id": imported.ref_id,
                "from_symbol": origin.symbol, "to_symbol": imported.symbol, "relation": "module_import",
                "basis": "static", "path": origin.path, "line": line})
            if len(module_edges) >= 2000:
                warnings.append("模块导入关系达到预算，检测可能不完整。")
                break
        if len(module_edges) >= 2000:
            break
    # Event registration and handler execution are different things. Keep
    # registration sites, handler references and DOM targets explicitly separate.
    action_bindings = []
    verified_hashes={path: expected for path, expected, _size in fingerprint}
    seen_actions = set()
    def add_action(path, line, target, event, handler, owner=None):
        if handler is None or handler.parse_quality != "static" or type(line) is not int or not 1 <= line <= len(texts[path].splitlines()):
            return
        if owner is not None and not owner.start_line <= line <= owner.end_line:
            return
        targets = aliases.get(target,set()) | {target}
        for item in sorted(targets):
            key = path, line, item, event, handler.ref_id
            if key in seen_actions:
                continue
            seen_actions.add(key)
            action_bindings.append({"binding_id":stable_id("action_binding",project_id,revision,*key),
                "target":item,"event":event,"handler_ref_id":handler.ref_id,
                "declaration_path":path,"declaration_line":line,"declaration_ref_id":owner.ref_id if owner else None,
                "declaration_file_sha256":verified_hashes.get(path),"handler_snippet_hash":handler.snippet_hash,
                "basis":"static_event_registration","candidate_only":True})
            if len(action_bindings)>=1600:
                break
    for path, action in action_metadata:
        if len(action_bindings)>=1600:
            warnings.append("DOM 操作绑定达到预算。");break
        line = action.get("line")
        if type(line) is not int:
            continue
        owners = [r for r in by_path[path] if r.symbol==action.get("owner") and
                  r.start_line<=line<=r.end_line and r.parse_quality=="static"]
        if len(owners)!=1:
            continue
        owner=owners[0]
        if "handler" in action:
            handler, why = resolve(owner,action["handler"])
            candidates = [handler] if handler else []
        else:
            candidates = [r for r in by_path[path] if r.parent==owner.symbol and
                          r.start_line==action.get("handler_start") and r.end_line==action.get("handler_end")]
        if len(candidates)==1:
            add_action(path,line,action["target"],action["event"],candidates[0],owner)
        else:
            warnings.append("事件处理函数的静态目标未知或有歧义。")
    for path, line, target, event, ref_id in html_actions:
        if len(action_bindings)>=1600:
            warnings.append("DOM 操作绑定达到预算。");break
        add_action(path,line,target,event,symbols.get(ref_id))
    result = SourceIndex(project_id, revision, binding, texts, symbols, edges, list(dict.fromkeys(warnings)),
                         dict(aliases), not warnings, module_edges, express_metadata,
                         {path: expected for path, expected, _size in fingerprint}, action_bindings)
    with _CACHE_LOCK:
        _CACHE[key] = result
        _CACHE.move_to_end(key)
        while len(_CACHE) > 6:
            _CACHE.popitem(last=False)
    return result


def source_ref(index: SourceIndex, symbol: Symbol, *, reason: str, evidence_ids: list[str] | None = None,
               case_ids: list[str] | None = None, basis: str = "static", kind: str = "candidate") -> dict:
    return {"ref_id": symbol.ref_id, "project_id": index.project_id, "revision": index.revision,
            "path": symbol.path, "symbol": symbol.symbol, "start_line": symbol.start_line, "end_line": symbol.end_line,
            "snippet_hash": symbol.snippet_hash, "reason": reason, "evidence_ids": list(dict.fromkeys(evidence_ids or [])),
            "case_ids": list(dict.fromkeys(case_ids or [])), "kind": kind,
            "basis": basis if symbol.parse_quality == "static" else "heuristic", "candidate_only": True}
