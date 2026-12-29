"""Read-only, snapshot-bound static review of a proposed source edit.

A proposed version exists only as bounded in-memory text, never an imported
module, command, saved project revision, source file, patch application or
runtime observation. Existing dependency edges retain their original hashes.
"""
from __future__ import annotations

from dataclasses import replace
from difflib import SequenceMatcher
from pathlib import PurePosixPath
from typing import Any
import re

from . import v2_cases, v2_projects
from .v2_common import error
from .source_index import SourceIndex, Symbol, build_source_index, digest, _scan_js, _scan_python, _make_symbol
from .source_graph import build_dependency_graph
from .source_parameter_impact import ChangeSpans, describe_changes
from .impact import build_impact
from .v6_source_review import _canonical, _excluded, _script_inputs

SCHEMA = "shipready.impact-preview.v1"
_MAX_LINES = 300
_MAX_TEXT = 32_000
_MAX_FILE = 320_000
_KEYS = {"ref_id", "path", "start_line", "end_line", "snippet_hash", "before", "after"}


def _validate(body: dict) -> dict:
    if not isinstance(body, dict) or set(body) - _KEYS:
        error(422, "IMPACT_PREVIEW_INVALID", "仅接受当前源码位置与修改前后片段。")
    path, start, end, before, after = (body.get(k) for k in ("path", "start_line", "end_line", "before", "after"))
    ref_id = body.get("ref_id")
    if (not _canonical(path) or _excluded(path) or type(start) is not int or type(end) is not int
        or not 1 <= start <= end <= 100_000 or end-start+1 > _MAX_LINES
        or not isinstance(before,str) or not isinstance(after,str) or not before
        or any(len(v.encode("utf-8","surrogatepass")) > _MAX_TEXT or re.search(r"[\ud800-\udfff]",v) or any(c in v for c in ("\x00","\r"))
               or any(len(line)>4000 for line in v.split("\n")) for v in (before,after))
        or len(before.split("\n")) != end-start+1 or len(after.split("\n")) > _MAX_LINES
        or ref_id is not None and (not isinstance(ref_id,str) or len(ref_id)>120)):
        error(422,"IMPACT_PREVIEW_INVALID","请选择有效源码文件及最多300行的原代码，粘贴有限修改内容。")
    if digest(before) != body.get("snippet_hash"):
        error(409,"IMPACT_BEFORE_MISMATCH","修改前片段与所选源码摘要不一致，请重新读取。")
    if before == after:
        error(422,"IMPACT_NO_CHANGE","修改前后相同，没有待分析修改。")
    return body


def _after_index(index: SourceIndex, path: str, text: str) -> SourceIndex | None:
    """Only bounded syntax facts from hypothetical text, never run anything."""
    if len(text.encode("utf-8")) > _MAX_FILE:
        return None
    ext=PurePosixPath(path).suffix.lower()
    if ext==".py":
        records=[("python",_scan_python(path,text))]
    else:
        sample=replace(index,texts={path:text})
        inputs,omitted=_script_inputs(sample,{path})
        if omitted or len(inputs)!=1:return None
        parsed,warnings=_scan_js(inputs)
        if warnings or len(parsed)!=1:return None
        item=inputs[0]
        records=[("typescript" if item["ext"] in {".ts",".tsx"} else "javascript",parsed.get(item["key"],{}))]
    symbols={}
    for language,record in records:
        if not record.get("symbols") or record.get("warnings"):
            return None
        for row in record["symbols"]:
            ref=_make_symbol(index.project_id,index.revision,path,text,row,language)
            if ref is not None and ref.parse_quality=="static":
                symbols[ref.ref_id]=ref
    if not symbols:return None
    return replace(index,texts={path:text},symbols=symbols,source_file_hashes={path:digest(text)},
                   source_binding="unverified",edges=[],module_edges=[],action_bindings=[])


def _change_rows(before: str, after: str, start: int) -> tuple[list[dict],set[int]]:
    old=before.split("\n");new=after.split("\n") if after else []
    rows=[];changed=set()
    for kind,a,b,c,d in SequenceMatcher(a=old,b=new,autojunk=False).get_opcodes():
        if kind=="equal":
            rows.extend({"kind":"context","old_line":start+i,"new_line":start+j,"text":old[i]}
                        for i,j in zip(range(a,b),range(c,d)))
        else:
            rows.extend({"kind":"remove","old_line":start+i,"new_line":None,"text":old[i]} for i in range(a,b))
            rows.extend({"kind":"add","old_line":None,"new_line":start+j,"text":new[j]} for j in range(c,d))
            changed.update(range(start+a,start+b))
            if a==b:changed.add(start+max(0,min(a,len(old)-1)))
    return rows,changed


def _mapped_spans(index, hypothetical, seed, path, changed):
    spans=ChangeSpans({path:changed})
    if hypothetical is None:return spans,False
    candidates=[r for r in hypothetical.symbols.values() if r.path==path and r.symbol==seed.symbol and r.parent==seed.parent]
    if len(candidates)!=1:return spans,False
    proposed=candidates[0]
    # Compare current and hypothetical facts, then translate ONLY their
    # common symbol identity back to the original, verified ref_id.
    delta=describe_changes(hypothetical,index,{path:set(range(proposed.start_line,proposed.end_line+1))})
    for key in ("parameters","configuration","writes"):
        lookup=getattr(delta,key)
        if proposed.ref_id in lookup:getattr(spans,key)[seed.ref_id]=lookup[proposed.ref_id]
    for (rid,name),fields in delta.state_fields.items():
        if rid==proposed.ref_id:spans.state_fields[seed.ref_id,name]=fields
    return spans,True


def preview_index(index: SourceIndex, manifest: dict, body: dict, *, cases: list[dict] | None=None) -> dict:
    body=_validate(body)
    path,start,end,before,after=(body[k] for k in ("path","start_line","end_line","before","after"))
    if path not in index.texts or path not in index.source_file_hashes:
        error(404,"IMPACT_SOURCE_UNAVAILABLE","当前版本没有可核验的所选源码。")
    original=index.texts[path]
    original_lines=original.splitlines()
    if end>len(original_lines) or "\n".join(original_lines[start-1:end])!=before:
        error(409,"IMPACT_BEFORE_MISMATCH","原代码已变化或范围不匹配，请重新读取当前版本。")
    candidates=[r for r in index.symbols.values() if r.path==path and r.parse_quality=="static"
                and r.start_line<=start<=end<=r.end_line and index.snippet(r)
                and digest(index.snippet(r))==r.snippet_hash]
    if body.get("ref_id") is not None:
        candidates=[r for r in candidates if r.ref_id==body["ref_id"]]
    if not candidates:
        error(409,"IMPACT_REF_MISMATCH","该片段不属于当前版本已核验的源码符号。")
    smallest=min(r.end_line-r.start_line for r in candidates)
    matches=[r for r in candidates if r.end_line-r.start_line==smallest]
    if len(matches)!=1:
        error(409,"IMPACT_REF_AMBIGUOUS","所选范围未唯一匹配源码符号，请缩小范围。")
    seed=matches[0]
    diff,changed=_change_rows(before,after,start)
    # If the caller explicitly chooses a broad module ref for an edit
    # inside another function, do not fabricate a module-wide impact.
    inner=[r for r in index.symbols.values() if r.path==path and r.symbol!="<module>"
           and r.ref_id!=seed.ref_id and any(r.start_line<=n<=r.end_line for n in changed)
           and (seed.symbol=="<module>" or r.start_line>=seed.start_line and r.end_line<=seed.end_line
                and r.end_line-r.start_line<seed.end_line-seed.start_line)]
    if inner:
        error(422,"IMPACT_SELECT_SYMBOL","变更跨越或落入另一个源码符号，请打开对应函数后选择局部代码。")
    proposed="\n".join(original_lines[:start-1]+(after.split("\n") if after else [])+original_lines[end:])
    if original.endswith(("\n","\r")):proposed+="\n"
    hypoth=_after_index(index,path,proposed)
    spans,paired=_mapped_spans(index,hypoth,seed,path,changed)
    unknown=["只分析原版本已有静态关系，计划文本未执行，不能证明改动会产生何种真实结果。"]
    if not paired:unknown.append("修改后的语法或符号无法唯一核验；仅保留原版本相关候选，新增/重命名关系未知。")
    if seed.symbol=="<module>" and not paired:
        # Do not expand a broad module seed to an arbitrary consumer.
        raw_paths=[];related={};expanded={};dimensions=[{"dimension":"configuration","status":"unknown","reason":"模块声明无法结构化比对。"}]
    else:
        graph=build_dependency_graph(index)
        approved=[c for c in cases or [] if c.get("project_id")==index.project_id and c.get("review_state")=="approved"]
        impact=build_impact(index,{},approved,[seed],[],kind="actual_revision_diff",candidates=[],graph=graph,
            service_prefix=(manifest.get("service") or {}).get("path_prefix","/"),change_spans=spans)
        raw_paths=impact["impact_paths"];related=impact["exact_regression_case_versions"]
        expanded=impact["expanded_or_ambiguous_case_versions"]
        if not paired:
            expanded={**expanded,**related};related={}
        dimensions=impact["unverified_dimensions"]
        unknown.extend(impact["unknowns"])
    paths=[]
    for row in raw_paths:
        p={**row,"candidate_only":True,"runtime_execution_confirmed":False,
           "evidence_kind":"STATIC_HYPOTHESIS","planned_change_only":True}
        if not paired:
            p["confidence"]="ambiguous_static_candidate"
            p["regression_scope"]="expanded_or_ambiguous" if p.get("regression_case_versions") else "unmapped"
            p["unknown_reason"]="新代码语义未唯一核验，原静态使用点仅候选。"
        paths.append(p)
    return {"schema":SCHEMA,"project_id":index.project_id,"revision":index.revision,
            "content_digest":manifest.get("content_digest"),"status":"STATIC_PREVIEW" if paired and index.coverage_complete else "PARTIAL",
            "source":{"path":path,"ref_id":seed.ref_id,"symbol":seed.symbol,"start_line":start,"end_line":end,
                      "snippet_hash":digest(before),"source_file_sha256":index.source_file_hashes[path]},
            "change":{"before":before,"after":after,"before_hash":digest(before),"after_hash":digest(after),"diff":diff},
            "impact_paths":paths,"unknowns":list(dict.fromkeys(unknown))[:100],"unverified_dimensions":dimensions,
            "coverage":{"source_snapshot_verified":True,"after_syntax_symbol_paired":paired,
                        "original_index_complete":index.coverage_complete,"runtime_coverage_confirmed":False},
            "related_case_versions":related,"expanded_case_versions":expanded,"limitations":["只读预测使用已有源文件及批准用例；无自动执行、写入、应用或模型分析。",
                      "计划修改可能新增/删除动态依赖；需要人工审查及独立复测。"],
            "evidence_kind":"STATIC_HYPOTHESIS","model_calls":0,"target_execution":False,"auto_apply":False}


def preview_impact(project_id: str, revision: str, body: dict) -> dict:
    body=_validate(body)
    manifest=v2_projects.get_revision(project_id,revision)
    if manifest.get("project_id")!=project_id or manifest.get("revision")!=revision:
        error(409,"IMPACT_SCOPE_MISMATCH","所选项目或版本不匹配。")
    rows=[r for r in manifest.get("files",[]) if isinstance(r,dict) and _canonical(r.get("path")) and not _excluded(r["path"])]
    if not any(r["path"]==body["path"] for r in rows):
        error(404,"IMPACT_SOURCE_UNAVAILABLE","所选文件不属于当前版本可审阅源码。")
    snapshot=v2_projects.snapshot_root(project_id,revision)
    index=build_source_index(snapshot,{**manifest,"files":rows})
    if body["path"] not in index.texts:
        index=build_source_index(snapshot,{**manifest,"files":[r for r in rows if r["path"]==body["path"]]})
        index=replace(index,coverage_complete=False,limitations=[*index.limitations,"仅索引所选文件，跨文件依赖未覆盖。"])
    return preview_index(index,manifest,body,cases=v2_cases.list_cases(project_id))
