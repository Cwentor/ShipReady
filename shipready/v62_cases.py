"""V6.2 finite UI draft compiler. Expected outcomes always come from a document.

Inputs to the pure compiler are server-owned extracted points and immutable
snapshot/profile metadata. The HTTP adapter recomputes them; callers cannot
supply arbitrary selectors or `actual` values. This is an unapproved preview,
not evidence that controls are reachable, tests have executed, or business
behaviour is correct.
"""
from __future__ import annotations

import hashlib
import re
from html.parser import HTMLParser
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from .runtime_trace import SECRET, SENSITIVE_VALUE
from .scenario_generation import target_digest
from .v2_cases import validate_draft
from .v2_projects import _reject_query, get_revision, snapshot_file_reader
from .v2_project_profile import get_project_profile

router = APIRouter(prefix="/api/v6")
_SCHEMA = "shipready.v62.ui-drafts/v1"
_ID = re.compile(r"[A-Za-z0-9_.:-]{1,120}\Z")
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_DOC_FIELDS = {"document_id", "version", "segment_id", "document_sha256", "text_sha256"}
_CATEGORIES = frozenset({"NORMAL", "BOUNDARY", "EMPTY_INVALID", "FORM_VALIDATION"})
_FILL_KINDS = frozenset({"text", "number", "search", "textarea", "email", "url", "tel", "date", "month", "week", "time", "datetime-local"})
_MAX_POINTS = 200
_MAX_DRAFTS = 100


class _Pending(ValueError):
    """A bounded human-readable reason, not a product failure verdict."""


def _need(condition: bool, reason: str) -> None:
    if not condition:
        raise _Pending(reason)


def _sha(value: Any) -> bool:
    return isinstance(value, str) and bool(_SHA.fullmatch(value))


def _value(value: Any, *, allow_empty: bool = True, limit: int = 300) -> bool:
    return (isinstance(value, str) and (allow_empty or bool(value.strip())) and len(value) <= limit
            and all(ch.isprintable() for ch in value) and not SENSITIVE_VALUE.search(value))


def _safe_id(value: Any) -> bool:
    return isinstance(value, str) and bool(_ID.fullmatch(value)) and not SECRET.search(value) and not SENSITIVE_VALUE.search(value)


def _provenance(point: dict) -> dict:
    ref = point.get("doc_ref")
    start, end = point.get("span_start"), point.get("span_end")
    text = point.get("text")
    _need(isinstance(ref, dict) and set(ref) == _DOC_FIELDS
          and isinstance(ref["document_id"], str) and bool(ref["document_id"])
          and type(ref["version"]) is int and ref["version"] > 0
          and isinstance(ref["segment_id"], str) and bool(ref["segment_id"])
          and _sha(ref["document_sha256"]) and _sha(ref["text_sha256"]),
          "缺少已核验的需求文档版本和片段摘要。")
    _need(type(start) is int and type(end) is int and 0 <= start < end
          and isinstance(text, str) and end-start == len(text) and len(text) <= 4000,
          "需求片段范围不完整，需人工核对。")
    from .knowledge_documents import normalize_reference
    normalize_reference(ref)
    source = point.get("source")
    _need(isinstance(source, dict) and source.get("document_ref") == ref
          and isinstance(source.get("text"), str), "需求原始片段未核验。")
    original = source["text"]
    span_sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    _need(hashlib.sha256(original.encode("utf-8")).hexdigest() == ref["text_sha256"]
          and end <= len(original) and original[start:end] == text
          and point.get("span_sha256") == span_sha,
          "文档片段摘要或范围已变化；不能生成草稿。")
    return {"document_ref": dict(ref), "span_start": start, "span_end": end,
            "point_text_sha256": span_sha}


# Literal display elements only; no implicit interactive selector expansion.
_DISPLAY_TAGS=frozenset({"p","div","span","section","article","main","header","footer","aside","nav",
                         "h1","h2","h3","h4","h5","h6","label","strong","em","b","i","small","pre","code",
                         "blockquote","figcaption","li","dt","dd","td","th","caption","summary"})
_NONVISUAL_ANCESTORS=frozenset({"head","script","style","template","noscript","iframe","object","embed",
                                "svg","math","canvas","audio","video","textarea","select","option","title","meta","link"})
_VOID_TAGS=frozenset({"area","base","br","col","embed","hr","img","input","link","meta","param","source","track","wbr"})
_HIDDEN_STYLE=re.compile(r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\s*(?:!important)?\s*(?:;|$)",re.I)


class _EntryLiterals(HTMLParser):
    """Count every literal attribute, record display-only source anchors.

    The finite budget is enforced on immutable entry bytes by the caller.
    This is static declaration evidence, never actual DOM or visibility.
    """
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.ids={}
        self.displays={}
        self.stack=[]

    def _record(self,tag,attrs):
        # Count repeated attributes and nonvisual tag occurrences as collisions.
        values=[value for key,value in attrs if key=="data-testid"]
        for value in values:
            if isinstance(value,str) and _ID.fullmatch(value):
                self.ids[value]=self.ids.get(value,0)+1
        attributes=dict(attrs)
        blocked=(tag in _NONVISUAL_ANCESTORS or len(attributes)!=len(attrs)
                 or "hidden" in attributes or "inert" in attributes
                 or (str(attributes.get("aria-hidden", "")).strip().lower()=="true")
                 or bool(_HIDDEN_STYLE.search(str(attributes.get("style", ""))))
                 or any(inert for _,inert in self.stack))
        if (not blocked and tag in _DISPLAY_TAGS and len(values)==1 and _safe_id(values[0])):
            self.displays[values[0]]={"line":self.getpos()[0],"tag":tag}
        return blocked

    def handle_starttag(self,tag,attrs):
        # HTML head end tag can legally be omitted before body starts.
        if tag=="body" and self.stack and self.stack[-1][0]=="head":
            self.stack.pop()
        blocked=self._record(tag,attrs)
        if tag not in _VOID_TAGS:
            if len(self.stack)>=256: raise ValueError("markup nesting budget")
            self.stack.append((tag,blocked))

    def handle_startendtag(self,tag,attrs):
        # HTML ignores self-closing syntax on nonvoid elements. Do not let
        # malformed <template/> or <script/> clear their blocked ancestry.
        self.handle_starttag(tag,attrs)

    def handle_endtag(self,tag):
        for i in range(len(self.stack)-1,-1,-1):
            if self.stack[i][0]==tag:
                del self.stack[i:]
                return


def _profile_entries(project: dict, profile: dict) -> tuple[list, str, str, dict, dict]:
    _need(project.get("can_run") is True and project.get("mode") == "static"
          and project.get("source_binding") == "verified",
          "仅为具有已核验静态构建产物的项目生成此类 UI 草稿；其他目标待人工准备。")
    _need(all(project.get(k) == profile.get(k) for k in ("project_id", "revision", "content_digest"))
          and _sha(project.get("content_digest")), "功能清单和项目版本不匹配。")
    entry = project.get("entry")
    files = [row for row in project.get("files", []) if isinstance(row, dict) and row.get("path") == entry]
    _need(isinstance(entry, str) and entry.lower().endswith((".html", ".htm"))
          and len(files) == 1 and _sha(files[0].get("sha256")), "未找到唯一可执行的静态入口文档。")
    controls = profile.get("controls")
    _need(isinstance(controls, list), "未找到已核验的静态控件定位清单。")
    # The profile may deduplicate identical attributes on the same source
    # line. Count all literal occurrences in the exact immutable HTML entry,
    # including non-control tags and repeated attributes, before compiling.
    size = files[0].get("size")
    _need(type(size) is int and 0 <= size <= 384*1024,
          "入口文档超出定位核验预算；不能声称定位唯一。")
    raw = snapshot_file_reader(project)(entry)
    _need(len(raw) == size and hashlib.sha256(raw).hexdigest() == files[0]["sha256"],
          "入口源码字节与固定清单不一致。")
    try:
        parser = _EntryLiterals()
        parser.feed(raw.decode("utf-8-sig"))
        parser.close()
    except (UnicodeError, ValueError, RecursionError, AssertionError):
        raise _Pending("入口源码无法安全核验定位唯一性。") from None
    return controls, entry, files[0]["sha256"], parser.ids, parser.displays


def _control(target: Any, controls: list, entry: str, digest: str, action: str, literal_counts: dict, displays: dict) -> dict:
    _need(isinstance(target, dict) and set(target) == {"test_id"} and _safe_id(target["test_id"]),
          "需求未明确给出可支持且无歧义的安全 test_id 定位。")
    locator = target["test_id"]
    rows = [row for row in controls if isinstance(row, dict) and row.get("test_id") == locator
            and row.get("source_path") == entry]
    # Strictly assertion-only: normal literal display nodes do not appear in
    # the old form-control inventory. Never use this fallback for click/fill.
    if not rows and action=="assert" and literal_counts.get(locator)==1 and locator in displays:
        display=displays[locator]
        return {"test_id":locator,"source_path":entry,"source_sha256":digest,
                "line":display["line"],"kind":"display","tag":display["tag"]}
    _need(len(rows) == 1 and literal_counts.get(locator) == 1,
          "静态入口中未找到唯一声明的需求定位；不猜测选择器。")
    row = rows[0]
    _need(row.get("source_sha256") == digest and type(row.get("line")) is int and row["line"] > 0,
          "定位源码与当前固定版本不一致。")
    if action == "fill":
        _need(row.get("kind") in _FILL_KINDS, "所声明控件不是支持输入的非敏感类型。")
    if action == "click":
        _need(row.get("trigger_kind") == "JS_CONTROL" and row.get("kind") == "button",
              "此定位不是明确的非原生提交按钮；保留人工审核，勿执行原生表单。")
    return {"test_id":locator,"source_path":entry,"source_sha256":digest,
            "line":row["line"],"kind":row.get("kind")}


def _compile(point: dict, project: dict, profile_ctx: tuple | None, profile_error: str | None) -> dict:
    _need(point.get("review_status") == "DRAFT_EXPLICIT", "需求中的行为或独立预期尚待人工确认。")
    provenance = _provenance(point)
    contract = point.get("ui_contract")
    _need(isinstance(contract, dict), "需求未给出完整可执行动作、独立预期及明确定位。")
    # Reparse the verified document span. Even internal forged contracts must
    # not substitute a convenient expected value or selector.
    from .v62_features import _contract, _plain_text
    parsed = _contract(_plain_text(point["text"]))
    _need(parsed is not None and parsed[0] == contract, "动作、定位或预期与需求原文不一致。")
    _need(profile_ctx is not None, profile_error or "未核验静态入口。")
    controls, entry, digest, literal_counts, displays = profile_ctx
    actions = contract.get("actions")
    if actions is None:
        actions = [contract["action"]] if isinstance(contract.get("action"), dict) else None
    _need(isinstance(actions, list) and len(actions) <= 4, "需求步骤超出支持范围或存在歧义。")
    if not actions:
        _need(contract.get("action") is None and point.get("action_kind") in {"open", "open_page", "OPEN", "OPEN_PAGE"},
              "空动作仅允许需求明确声明打开页面后即检查。")
    category = contract.get("category", point.get("category", "NORMAL"))
    _need(category in _CATEGORIES, "此场景分类暂不支持自动生成。")
    steps = [{"action":"open"}]
    refs = []
    has_empty = False
    for action in actions:
        _need(isinstance(action, dict) and action.get("kind") in {"fill", "click"}
              and set(action) == ({"kind", "target", "value"} if action.get("kind") == "fill" else {"kind", "target"}),
              "仅支持明确的输入和非原生提交按钮点击。")
        kind, target = action["kind"], action["target"]
        refs.append(_control(target, controls, entry, digest, kind, literal_counts, displays))
        step = {"action":kind,"target":dict(target)}
        if kind == "fill":
            _need(_value(action["value"]), "输入值不安全、过长或未明确给定。")
            step["value"] = action["value"]
            has_empty = has_empty or action["value"] == ""
        steps.append(step)
    assertion = contract.get("assertion")
    _need(isinstance(assertion, dict) and set(assertion) == {"kind", "target", "expected"}
          and assertion.get("kind") in {"text", "visible"}, "必须明确给出独立文本或可见性断言。")
    kind, expected = assertion["kind"], assertion["expected"]
    _need((_value(expected) if kind == "text" else type(expected) is bool), "独立预期值不安全或缺失。")
    refs.append(_control(assertion["target"], controls, entry, digest, "assert", literal_counts, displays))
    _need(category != "EMPTY_INVALID" or has_empty, "异常空值场景须含明确空值输入。")
    if has_empty:
        category = "EMPTY_INVALID"
    _need(category not in {"BOUNDARY", "FORM_VALIDATION"} or any(a["kind"] == "fill" for a in actions),
          "边界和表单场景须明确具体输入。")
    point_id = point.get("point_id")
    _need(isinstance(point_id, str) and 0 < len(point_id) <= 120, "功能点标识缺失。")
    title = point.get("title")
    if not _value(title, allow_empty=False, limit=140):
        title = "文档功能点 " + point_id[:40]
    definition = validate_draft({"project_id":project["project_id"],"title":title,
        "requirement_refs":[{"id":point_id,"source":"verified_requirement_document",**provenance}],
        "oracle_source":{"kind":"v62_document_draft","source":"已导入需求文档的明确独立预期；待人工确认",
                         **provenance,"revision":project["revision"],"target_digest":target_digest(project)},
        "preconditions":["在独立静态快照和隔离浏览器上下文中测试；执行前须审核需求、定位和独立预期。"],
        "steps":steps,"assertions":[{"kind":kind,"target":dict(assertion["target"]),"expected":expected}],
        "cleanup":"仅独立浏览器上下文；不修改原工程。"})
    # Deduplicate only source evidence entries, not different requirement points.
    unique = {row["test_id"]:row for row in refs}
    return {"point_id":point_id,"category":category,"definition":definition,"locator_refs":list(unique.values()),
            "doc_ref":provenance["document_ref"],"requires_approval":True,
            "status":"DRAFT_NOT_EXECUTED"}


def generate_ui_drafts(points: list, project: dict, profile: dict) -> dict:
    """Generate finite UI drafts and explicit gaps; never save, approve or run."""
    if not isinstance(points, list):
        raise ValueError("points must be list")
    drafts, pending = [], []
    profile_ctx, profile_error = None, None
    try:
        profile_ctx = _profile_entries(project, profile)
    except _Pending as exc:
        profile_error = str(exc)
    except (HTTPException, ValueError, TypeError, KeyError):
        profile_error = "静态入口源码或清单未能重新核验；不生成可运行草稿。"
    for index, point in enumerate(points[:_MAX_POINTS]):
        point_id = point.get("point_id") if isinstance(point, dict) else None
        try:
            _need(isinstance(point, dict), "功能点格式不完整。")
            _need(len(drafts) < _MAX_DRAFTS, "生成草稿达到本轮显示预算；仍待人工选择。")
            drafts.append(_compile(point, project, profile_ctx, profile_error))
        except _Pending as exc:
            pending.append({"point_id":point_id,"reason":str(exc),"status":"PENDING_REVIEW"})
        except (HTTPException, ValueError, TypeError, KeyError):
            pending.append({"point_id":point_id,"reason":"草稿未通过受限用例验证；请检查独立预期和定位。","status":"PENDING_REVIEW"})
    return {"schema":_SCHEMA,"project_id":project["project_id"],"revision":project["revision"],
            "content_digest":project["content_digest"],"drafts":drafts,"pending":pending,
            "counts":{"total":len(points),"drafts":len(drafts),"pending":len(points)-len(drafts),
                      "omitted":max(0,len(points)-_MAX_POINTS)},
            "model_calls":0,"target_execution":False,"requires_explicit_case_approval":True,
            "limitations":["需求原文语义不足或定位未核验时保留待人工确认；不从实际页面输出倒推预期。",
                           "生成草稿率不等同准确率、运行通过率或业务覆盖率；须进行独立审核和实际 Playwright 验证。"]}


def is_document_draft(case: dict) -> bool:
    oracle = case.get("oracle_source")
    return isinstance(oracle, dict) and oracle.get("kind") == "v62_document_draft"


def validate_document_draft(case: dict, project: dict | None = None) -> dict:
    """Recreate a persisted draft before approval/queue (outside a write lock).

    Only its exact document and current version can supply acceptance values.
    Human-written and fixed-synthetic cases use their existing validation.
    """
    from .knowledge_documents import normalize_reference
    from .v2_cases import rule_digest
    from .v2_common import error
    from .v62_features import get_functional_points
    if not is_document_draft(case):
        error(409,"V62_DOCUMENT_DRAFT_INVALID","不是受限文档草稿。")
    oracle = case["oracle_source"]
    revision = oracle.get("revision")
    if not isinstance(revision,str) or not revision:
        error(409,"V62_DOCUMENT_DRAFT_INVALID","草稿缺少固定项目版本。")
    project = project if project is not None else get_revision(case["project_id"],revision)
    if ((project.get("project_id"), project.get("revision")) != (case.get("project_id"), revision)
            or oracle.get("target_digest") != target_digest(project)):
        error(409,"V62_DOCUMENT_TARGET_STALE","草稿不属于所选的固定项目版本；请重新生成。")
    if (not isinstance(case.get("rule_digest"),str) or rule_digest(case) != case["rule_digest"]):
        error(409,"V62_DOCUMENT_DRAFT_INVALID","保存的草稿规则摘要不一致。")
    ref = normalize_reference(oracle.get("document_ref"))
    report = get_functional_points(case["project_id"], revision, ref["document_id"], ref["version"])
    if ((report.get("project_id"),report.get("revision"),report.get("content_digest")) !=
            (project["project_id"],project["revision"],project["content_digest"])):
        error(409,"V62_DOCUMENT_TARGET_STALE","需求和项目版本不一致。")
    profile = get_project_profile(case["project_id"],revision)
    regenerated = generate_ui_drafts(report["points"],project,profile)
    matches = [r for r in regenerated["drafts"] if r["doc_ref"] == ref
               and rule_digest(r["definition"]) == case["rule_digest"]]
    if len(matches) != 1:
        error(409,"V62_DOCUMENT_DRAFT_CHANGED","草稿步骤、独立预期或需求引用与核验原文不一致；请重新生成。")
    return {"case_id":case["case_id"],"case_version":case["case_version"],
            "project_id":case["project_id"],"rule_digest":case["rule_digest"],"revision":revision,
            "document_ref":ref,"span_start":oracle.get("span_start"),"span_end":oracle.get("span_end"),
            "point_text_sha256":oracle.get("point_text_sha256")}


def recheck_document_draft_transaction(conn,case: dict,proof: dict, *, require_approved: bool=False) -> None:
    """Same-connection recheck while caller owns the final write transaction.

    No nested DB connection or parser invocation here: exact semantic digest
    was already reproduced against manifest-bound source, and the currently
    stored document version/source must still match the approved span.
    """
    from .knowledge_documents import resolved_source
    from .v2_cases import rule_digest
    from .v2_common import error
    if (not is_document_draft(case) or any(case.get(k)!=proof.get(k) for k in ("case_id","case_version","project_id","rule_digest"))
            or rule_digest(case)!=proof["rule_digest"] or require_approved and case.get("review_state")!="approved"):
        error(409,"V62_DOCUMENT_DRAFT_CHANGED","草稿在核验期间发生改变，未批准或执行。")
    oracle=case["oracle_source"]
    if any(oracle.get(k)!=proof[k] for k in ("revision","document_ref","span_start","span_end","point_text_sha256")):
        error(409,"V62_DOCUMENT_DRAFT_CHANGED","需求绑定在核验期间发生改变。")
    source=resolved_source(conn,case["project_id"],proof["revision"],proof["document_ref"],current=True)
    text=source.get("text"); start=proof["span_start"]; end=proof["span_end"]
    if (not isinstance(text,str) or type(start) is not int or type(end) is not int or not 0<=start<end<=len(text)
            or hashlib.sha256(text[start:end].encode("utf-8")).hexdigest()!=proof["point_text_sha256"]):
        error(409,"V62_DOCUMENT_DRAFT_CHANGED","需求片段已经改变，未批准或执行。")

@router.get("/projects/{project_id}/revisions/{revision}/ui-drafts")
def ui_drafts_route(project_id: str, revision: str, request: Request, document_id: str | None = None, version: int | None = None) -> dict:
    _reject_query(request, {"document_id", "version"})
    if (document_id is None) != (version is None):
        from .v2_common import error
        error(422, "INVALID_DOCUMENT_SELECTION", "文档编号和版本必须同时提供。")
    from .v62_features import get_functional_points
    report = get_functional_points(project_id, revision, document_id, version)
    project = get_revision(project_id, revision)
    profile = get_project_profile(project_id, revision)
    return generate_ui_drafts(report["points"], project, profile)