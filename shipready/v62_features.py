"""Deterministic requirement-clause extraction and exact static locator candidates.

This is a reviewable *draft* inventory, not business proof or test coverage.
No model, target execution, generated selector guess, or document mutation.
"""
from __future__ import annotations

import hashlib
import json
import re
from html.parser import HTMLParser
from pathlib import PurePosixPath
from typing import Any

from fastapi import APIRouter, Request

from .knowledge_documents import normalize_reference
from .v2_common import error
from .v2_projects import _reject_query, get_revision

router = APIRouter(prefix="/api/v6")
SCHEMA = "shipready.functional-points/v1"
MAX_POINTS = 300
MAX_INPUT_CHARS = 300_000
MAX_CLAUSE_CHARS = 2_000
MAX_VALUE_CHARS = 300
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_TEST_ID = r"[A-Za-z0-9_.:-]{1,120}"
_MARKER = re.compile(r"\[test_id:(" + _TEST_ID + r")\]")
_Q = r'[“”]([^“”\r\n]{0,300})[“”]'
# Match opening/closing Chinese or straight double quotes, but never a mixed pair.
_QUOTE = r'(?:“([^“”\r\n]{0,300})”|"([^"\r\n]{0,300})")'
_LEAD = re.compile(r"^(?:[-*+]\s+|\d{1,4}[.)、]\s*|[（(]\d{1,4}[）)]\s*|(?:功能|需求)\s*[：:]\s*)")
_HEADING = re.compile(r"^#{1,6}[ \t]+")
_PLAIN = re.compile(r"^(?:当(?P<when>.+?)时|打开页面时)\s*[，,]\s*(?P<expected>.+)$")
_CAPABILITY = re.compile(r"^(?P<actor>[^，,。；;]{1,40}?)\s*(?P<modal>应(?:当|该)?(?:支持|提供|允许|能够|能)|必须(?:支持|提供|允许|能够|能)?|支持|允许|可以|能够|不得|禁止)\s*(?P<action>[^。；;]{1,500})$")
_EXPECT = re.compile(r"(?:应(?:当|该)?|必须|不得|不应|shall|must|should)\s*", re.I)
_VAGUE = re.compile(r"合理|适当|及时|正常处理|尽可能|足够|性能良好|友好|etc\.?|as appropriate|reasonable", re.I)


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def _quoted(match: re.Match, first: int) -> str:
    value = match.group(first)
    return value if value is not None else match.group(first + 1)


def _spans(text: str):
    """Preserve exact codepoint offsets. Split only outside explicit quotes.

    Markdown heading/fenced code is excluded rather than read as requirements;
    unparsed prose is retained as pending, not silently dropped.
    """
    start = 0
    quote = None
    fence = None
    for line in text.splitlines(keepends=True):
        end_line = start + len(line)
        stripped = line.strip()
        marker=re.match(r"^(`{3,}|~{3,})(.*)$",stripped)
        if marker and fence is None:
            fence=marker.group(1)
            yield None,start,end_line,"CODE_FENCE"
            start=end_line;continue
        if fence is not None or _HEADING.match(stripped):
            if fence is not None and marker and marker.group(1)[0]==fence[0] and len(marker.group(1))>=len(fence) and not marker.group(2).strip():
                fence=None
            yield None, start, end_line, "CODE_FENCE" if marker or fence is not None else "HEADING"
            start = end_line
            continue
        piece = start
        quote = None
        for pos in range(start, end_line):
            ch = text[pos]
            if quote:
                if ch == quote:
                    quote = None
            elif ch in ('“', '"', '‘'):
                quote = {'“': '”', '"': '"', '‘': '’'}[ch]
            elif ch in "。；;！？!？\r\n":
                yield (*_trim_span(text, piece, pos + 1), None)
                piece = pos + 1
        if piece < end_line:
            yield (*_trim_span(text, piece, end_line), None)
        start = end_line


def _trim_span(text, start, end):
    while start < end and text[start].isspace(): start += 1
    while end > start and text[end-1].isspace(): end -= 1
    return text[start:end] if start < end else None, start, end


def _plain_text(text: str) -> str:
    out = text.strip()
    for _ in range(2):
        out = _LEAD.sub("", out, count=1)
    return out.rstrip("。；;！？!？ \t")


def _target(value: str) -> dict:
    return {"test_id": value}


def _action_prefix(text: str):
    # A closed grammar. All actions and values are explicit in the document.
    marker = r"\[test_id:(" + _TEST_ID + r")\]"
    result = re.fullmatch(r"当\s*点击\s*" + marker + r"\s*时", text)
    if result:
        return [{"kind":"click", "target":_target(result.group(1))}]
    result = re.fullmatch(r"当\s*在\s*" + marker + r"\s*输入\s*" + _QUOTE +
                          r"\s*(?:[，,]\s*)?(?:并\s*点击\s*" + marker + r"\s*)?时", text)
    if result:
        out = [{"kind":"fill", "target":_target(result.group(1)), "value":_quoted(result,2)}]
        if result.group(4): out.append({"kind":"click", "target":_target(result.group(4))})
        return out
    if re.fullmatch(r"打开页面\s*时", text): return []
    return None


def _assertion_text(text: str) -> dict | None:
    marker = r"\[test_id:(" + _TEST_ID + r")\]"
    modal = r"(?:应(?:当|该)?|必须)\s*"
    # Allow either position of the explicitly named target.
    for expression in (modal+r"显示\s*"+marker+r"\s*文本\s*"+_QUOTE,
                       marker+r"\s*"+modal+r"显示\s*文本\s*"+_QUOTE):
        result = re.fullmatch(expression, text)
        if result:
            return {"kind":"text", "target":_target(result.group(1)), "expected":_quoted(result,2)}
    result = re.fullmatch(marker+r"\s*"+modal+r"(?:可见|显示)", text)
    if result: return {"kind":"visible","target":_target(result.group(1)),"expected":True}
    result = re.fullmatch(modal+r"(?:显示|可见)\s*"+marker, text)
    if result: return {"kind":"visible","target":_target(result.group(1)),"expected":True}
    return None


def _contract(text: str):
    # Split at a trigger delimiter, never inside quotes. Multiple plausible
    # parse results are rejected rather than selecting a convenient reading.
    candidates = []
    for sep in re.finditer(r"时\s*[，,]\s*", text):
        left, right = text[:sep.start()+1], text[sep.end():]
        actions = _action_prefix(left)
        assertion = _assertion_text(right)
        if actions is not None and assertion:
            candidates.append((actions, assertion, left, right))
    if len(candidates) != 1: return None
    actions, assertion, left, right = candidates[0]
    # If extra test-id tokens are embedded inside quoted values, avoid
    # suggesting a novel action/selector based on a data value.
    expected_count = len(actions) + 1
    if len(_MARKER.findall(text)) != expected_count: return None
    category = "EMPTY_INVALID" if any(a["kind"]=="fill" and a.get("value")=="" for a in actions) else "NORMAL"
    return {"actions":actions,"action":actions[0] if actions else None,
            "assertion":assertion,"category":category}, left, right


def _verified_nodes(tree: dict | None):
    if not isinstance(tree, dict): return []
    out=[]
    def walk(nodes):
        for node in nodes:
            if not isinstance(node,dict): continue
            if node.get("verified_source") is True and node.get("basis")=="static": out.append(node)
            walk(node.get("children", []))
    walk(tree.get("nodes", []))
    return out


class _LiteralMarkup(HTMLParser):
    """Count occurrences, not deduplicated profile rows (same-line duplicates
    are real ambiguity). Never interpret scripts, Vue bindings, or expressions.
    """
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.ids={}
    def handle_starttag(self, tag, attrs):
        if tag in {'script','style'}:return
        static=[value for key,value in attrs if key=='data-testid']
        # Duplicate attributes are themselves ambiguous. A repeated test-id
        # value contributes once for each occurrence so it cannot look unique.
        for value in static:
            if isinstance(value,str) and re.fullmatch(_TEST_ID,value):self.ids[value]=self.ids.get(value,0)+1
    def handle_startendtag(self,tag,attrs):self.handle_starttag(tag,attrs)


def _markup_inventory(profile,meta):
    from .v2_projects import snapshot_file_reader
    reader=snapshot_file_reader(meta)
    paths=sorted({r.get("source_path") for r in profile.get("controls",[])+profile.get("forms",[]) if isinstance(r,dict) and isinstance(r.get("source_path"),str)})
    sizes={r["path"]:r["size"] for r in meta["files"]}
    out={};total=0
    for path in paths:
        size=sizes.get(path)
        # Existing profile per-file/global byte budget; never traverse a live
        # directory or silently extend parser limits to follow a named control.
        if PurePosixPath(path).suffix.casefold() not in {'.html','.htm','.vue'} or type(size) is not int or size>384*1024 or total+size>5*1024*1024:continue
        try:
            raw=reader(path);total+=len(raw);parser=_LiteralMarkup();parser.feed(raw.decode('utf-8-sig'));parser.close();out[path]=parser.ids
        except (UnicodeError,ValueError):continue
    return out


def _source_candidates(contract, profile, tree, manifest, markup_inventory):
    if not contract or not isinstance(profile,dict): return []
    ids=list(dict.fromkeys(a["target"]["test_id"] for a in contract["actions"]+[contract["assertion"]]))
    nodes=_verified_nodes(tree)
    out=[]
    for test_id in ids:
        rows=[]
        for row in profile.get("controls",[])+profile.get("forms",[]):
            if not isinstance(row,dict) or row.get("test_id")!=test_id: continue
            path,line,sha=row.get("source_path"),row.get("line"),row.get("source_sha256")
            if not isinstance(path,str) or not isinstance(sha,str) or not _SHA.fullmatch(sha) or manifest.get(path)!=sha or type(line) is not int or line<1: continue
            key=(path,line,sha)
            if key not in rows: rows.append(key)
        # Profile can deduplicate two tags on one line. Recount literal
        # markup in immutable bytes before calling a candidate individually
        # identifiable. This remains static evidence, not DOM uniqueness.
        occurrence_count=sum(ids.get(test_id,0) for ids in markup_inventory.values())
        if len(rows)!=1 or occurrence_count>1:
            out.append({"test_id":test_id,"status":"AMBIGUOUS" if len(rows)>1 or occurrence_count>1 else "NOT_FOUND_IN_STATIC_INVENTORY","candidate_count":max(len(rows),occurrence_count),"runtime_verified":False})
            continue
        path,line,sha=rows[0]
        if path not in markup_inventory or markup_inventory[path].get(test_id)!=1:
            out.append({"test_id":test_id,"status":"LITERAL_CANDIDATE_UNIQUENESS_UNVERIFIED","path":path,"line":line,"source_sha256":sha,"candidate_count":1,"candidate_only":True,"runtime_verified":False})
            continue
        features=[n["id"] for n in nodes if n.get("location")=={"path":path,"line":line,"sha256":sha} and isinstance(n.get("id"),str)]
        out.append({"test_id":test_id,"status":"EXACT_LITERAL_CANDIDATE","path":path,"line":line,"source_sha256":sha,
                    "feature_ids":features[:20],"candidate_count":1,"candidate_only":True,"runtime_verified":False})
    return out


def extract_functional_points(segments: list[dict], source_tree: dict | None = None, *, profile: dict | None = None,
                              manifest: dict[str,str] | None = None, markup_inventory: dict | None = None) -> dict:
    """Extract immutable source spans; caller supplies only verified segments.

    `reference` and the exact `source.text` must agree with the SHA. Client
    supplied source data is never passed by an HTTP route to this pure helper.
    """
    points=[]; seen_refs=set(); counts={"clauses":0,"draft_explicit":0,"needs_review":0,"ui_contract_ready":0,
                                           "headings_or_code_omitted":0,"limit_omitted":0,"source_linked_points":0}
    char_count=0
    for segment in segments:
        ref=normalize_reference(segment["reference"])
        if tuple(sorted(ref.items())) in seen_refs: error(409,"DUPLICATE_REQUIREMENT_REFERENCE","文档引用重复。")
        seen_refs.add(tuple(sorted(ref.items())))
        source=segment["source"]; text=source.get("text")
        if not isinstance(text,str) or source.get("document_ref")!=ref or hashlib.sha256(text.encode("utf-8")).hexdigest()!=ref["text_sha256"]:
            error(409,"DOCUMENT_REFERENCE_INVALID","需求原文与固定引用摘要不一致。")
        char_count+=len(text)
        if char_count>MAX_INPUT_CHARS:
            error(413,"FUNCTIONAL_POINT_LIMIT","需求文字超出提取预算；请单独选择文档。")
        for clause,start,end,omit in _spans(text):
            if omit:
                counts["headings_or_code_omitted"]+=1;continue
            if not clause or not clause.strip("。；;！？!？.，,、 \t"):continue
            counts["clauses"]+=1
            if len(points)>=MAX_POINTS:
                counts["limit_omitted"]+=1;continue
            plain=_plain_text(clause)
            parsed=_contract(plain) if len(clause)<=MAX_CLAUSE_CHARS else None
            contract=None; trigger=None; expected=None; issues=[]
            if parsed:
                contract,trigger,expected=parsed
                status="DRAFT_EXPLICIT"
            else:
                match=_PLAIN.fullmatch(plain) if len(clause)<=MAX_CLAUSE_CHARS else None
                if match and _EXPECT.search(match.group("expected")) and not _VAGUE.search(match.group("expected")):
                    trigger=match.group("when") or "打开页面";expected=match.group("expected")
                    status="DRAFT_EXPLICIT";issues.append("NO_EXACT_UI_CONTRACT")
                else:
                    capability=_CAPABILITY.fullmatch(plain) if len(clause)<=MAX_CLAUSE_CHARS else None
                    if capability and not _VAGUE.search(capability.group("action")):
                        # A capability sentence identifies a draft functional
                        # point, but has no separately declared trigger or
                        # observed expected result. Do not synthesize either.
                        status="DRAFT_EXPLICIT"
                        trigger=capability.group('action')
                        issues.extend(("NO_EXACT_UI_CONTRACT","NO_EXPLICIT_EXPECTED_RESULT"))
                    else:
                        status="NEEDS_REVIEW";issues.append("CLAUSE_TOO_LONG" if len(clause)>MAX_CLAUSE_CHARS else "AMBIGUOUS_OR_UNSUPPORTED_REQUIREMENT")
                # Explicit marker grammar failure is always pending, even if
                # a human-readable trigger/outcome could be recognized.
                if "[test_id:" in plain:
                    status="NEEDS_REVIEW";issues.append("INVALID_OR_UNSUPPORTED_UI_CONTRACT")
            counts["draft_explicit" if status=="DRAFT_EXPLICIT" else "needs_review"]+=1
            if contract:counts["ui_contract_ready"]+=1
            candidates=_source_candidates(contract, profile,source_tree,manifest or {},markup_inventory or {})
            if candidates and all(r["status"]=="EXACT_LITERAL_CANDIDATE" for r in candidates):counts["source_linked_points"]+=1
            action_kind=(contract["action"]["kind"] if contract["action"] else "open") if contract else None
            points.append({"point_id":"fp_"+_digest([ref,start,end,clause])[:32],"title":plain[:120],"text":clause,
                           "doc_ref":ref,"span_start":start,"span_end":end,"source":source,
                           "span_sha256":hashlib.sha256(clause.encode("utf-8")).hexdigest(),
                           "review_status":status,"action_kind":action_kind,"action_text":trigger,"expected_text":expected,
                           "ui_contract":contract,"source_candidates":candidates,"issues":issues,
                           "candidate_only":True,"runtime_verified":False})
    # Two clauses declaring the same action sequence and assertion target but
    # different exact expected values cannot both be promoted for generation.
    # Preserve both original references and disclose conflict, never choose by
    # source behavior or order. This is a bounded exact comparison, not a
    # semantic completeness claim.
    groups={}
    for point in points:
        c=point["ui_contract"]
        if not c:continue
        a=c["assertion"]
        key=_digest([c["actions"],a["target"],a["kind"]])
        groups.setdefault(key,[]).append(point)
    for group in groups.values():
        if len({_digest(p["ui_contract"]["assertion"]["expected"]) for p in group})<2:continue
        for point in group:
            point["review_status"]="NEEDS_REVIEW"
            point["issues"].append("CONFLICTING_EXACT_EXPECTATIONS")
            point["ui_contract"]=None
            counts["draft_explicit"]-=1;counts["needs_review"]+=1;counts["ui_contract_ready"]-=1
            if point["source_candidates"] and all(r["status"]=="EXACT_LITERAL_CANDIDATE" for r in point["source_candidates"]):
                counts["source_linked_points"]-=1
    if counts["limit_omitted"]:
        # Hidden clauses may conflict with earlier drafts. Never authorize
        # executable suggestions from an incomplete conflict inventory.
        for point in points:
            if point["ui_contract"] is None:continue
            point["review_status"]="NEEDS_REVIEW"
            point["issues"].append("INCOMPLETE_INVENTORY_CONFLICT_UNCHECKED")
            point["ui_contract"]=None
            counts["draft_explicit"]-=1;counts["needs_review"]+=1;counts["ui_contract_ready"]-=1
            if point["source_candidates"] and all(r["status"]=="EXACT_LITERAL_CANDIDATE" for r in point["source_candidates"]):
                counts["source_linked_points"]-=1
    return {"points":points,"counts":counts,"coverage":{"status":"NO_REQUIREMENTS" if not counts["clauses"] else "PARTIAL" if counts["limit_omitted"] or counts["needs_review"] else "DRAFT_ONLY",
        "denominator":"非空需求子句（仅文档提取范围，非整体功能覆盖率）","business_coverage":None,
        "source_candidate_count":len(_verified_nodes(source_tree)),"limit_omitted":counts["limit_omitted"]}}


def get_functional_points(project_id: str, revision: str, document_id: str | None=None,version: int | None=None) -> dict:
    from .v62_requirements import verified_requirements
    from .v6_feature_tree import get_feature_tree
    from .v2_project_profile import get_project_profile
    meta=get_revision(project_id,revision)
    docs=verified_requirements(project_id,revision,document_id,version)
    if (docs.get("project_id"),docs.get("revision"))!=(project_id,revision):error(409,"REQUIREMENT_SCOPE_MISMATCH","需求版本不一致。")
    tree=get_feature_tree(project_id,revision,"all",_apply_manual_labels=False)
    profile=get_project_profile(project_id,revision)
    for report in (tree,profile):
        if (report.get("project_id"),report.get("revision"),report.get("content_digest"))!=(project_id,revision,meta["content_digest"]):
            error(409,"FUNCTIONAL_POINT_SCOPE_MISMATCH","源码快照版本不一致。")
    result=extract_functional_points(docs["segments"],tree,profile=profile,manifest={r["path"]:r["sha256"] for r in meta["files"]},markup_inventory=_markup_inventory(profile,meta))
    return {"schema":SCHEMA,"project_id":project_id,"revision":revision,"content_digest":meta["content_digest"],
            "document_id":document_id,"document_version":version,"documents":docs["documents"],**result,
            "model_calls":0,"target_execution":False,"test_execution":False,"automatic_approval":False}


@router.get("/projects/{project_id}/revisions/{revision}/functional-points")
def functional_points_route(project_id:str,revision:str,request:Request,document_id:str|None=None,version:int|None=None):
    _reject_query(request,{"document_id","version"})
    if (document_id is None)!=(version is None):error(422,"INVALID_DOCUMENT_SELECTION","文档编号和版本必须同时提供。")
    return get_functional_points(project_id,revision,document_id,version)