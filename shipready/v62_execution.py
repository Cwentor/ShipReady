"""Bounded, authenticated demo of actual requirement -> generated UI case -> Playwright.

No input path, project, model, command or external URL is accepted. A single
synthetic demonstration is persisted per verified isolated demo store. Existing
production import, oracle approval, case validation and runner provide the
execution, not a scripted PASS result. A fixed author-defined gold benchmark
checks the generated definitions before the synthetic-only approval transition.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from collections import Counter
from threading import RLock
from contextlib import closing

from fastapi import APIRouter, Body, Request

from . import knowledge_documents, v2_cases, v2_knowledge, v2_projects, v2_runs
from .v2_agent_analysis import _loopback
from .v2_common import connect, data_dir, error
from .v2_project_profile import get_project_profile
from .v6_demo import MARKER, SEED_SHA

router = APIRouter(prefix="/api/v6/demo/qa-flow")
SCHEMA = "shipready.v62.demo-qa-flow/v1"
_MAX_ATTEMPTS = 5
_REGISTER = RLock()
_PREPARING: set = set()

# Fixed synthetic specification, independently authored before execution. Its
# oracle values are NOT extracted from the page, current state, or test results.
_REQ_CLICK = "当点击 [test_id:btn-submit] 时，应显示 [test_id:status] 文本“Saved”。"
_REQ_FILL = "当在 [test_id:name] 输入“Ada”时，[test_id:result] 应显示文本“Hello Ada”。"
_REQ_EMPTY = "当在 [test_id:name] 输入“”时，[test_id:result] 应显示文本“Required”。"
_REQ_UNKNOWN = "系统应合理处理异常。"
_DOCUMENT = "\n\n".join((_REQ_CLICK, _REQ_FILL, _REQ_EMPTY, _REQ_UNKNOWN)) + "\n"
GOLD = {
    _REQ_CLICK: ("click", "btn-submit", None, "status", "Saved"),
    _REQ_FILL: ("fill", "name", "Ada", "result", "Hello Ada"),
    _REQ_EMPTY: ("fill", "name", "", "result", "Required"),
}
_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>交互验收合成示例</title></head><body>
<h1>交互验收合成示例</h1>
<label>名称<input type="text" data-testid="name" value="Start"></label>
<button type="button" data-testid="btn-submit">保存</button>
<p>状态 <output data-testid="status">Ready</output></p>
<p>结果 <output data-testid="result">Hello Start</output></p>
<script src="app.js"></script></body></html>"""
_SCRIPT = """const name = document.querySelector('[data-testid="name"]');
const result = document.querySelector('[data-testid="result"]');
const status = document.querySelector('[data-testid="status"]');
name.addEventListener('input', () => { result.textContent = name.value ? 'Hello ' + name.value : 'Missing'; });
document.querySelector('[data-testid="btn-submit"]').addEventListener('click', () => { status.textContent = 'Saved'; });
"""
# The deliberate empty-input fault is a separate implementation outcome. It
# must never appear in the generated expected value or affect accuracy scoring.
_FIXED_FILES = {"index.html": _HTML, "app.js": _SCRIPT}
_DOCUMENT_NAME = "内置合成需求.txt"


def _guard(request: Request, *, write: bool = False) -> None:
    _loopback(request, code="DEMO_QA_LOOPBACK_ONLY", detail="测试演示仅支持可信本机操作。")
    auth = getattr(request.app.state, "auth", None)
    if auth is None or auth.mode != "demo" or auth.directory.resolve() != data_dir().resolve():
        error(403, "DEMO_QA_ONLY", "该入口仅运行独立演示的固定合成项目。")
    active = auth._session(request)
    if not active or (write and not auth._csrf_valid(request, active)):
        error(403, "DEMO_QA_SESSION_REQUIRED", "请刷新并进入本机演示会话。")
    if request.query_params:
        error(422, "DEMO_QA_INVALID_INPUT", "固定测试不接受查询参数。")
    marker = data_dir() / MARKER
    try:
        if marker.is_symlink() or json.loads(marker.read_text("utf-8")) != {"seed_sha256": SEED_SHA}:
            raise ValueError
    except (OSError, ValueError, UnicodeError):
        error(409, "DEMO_QA_STORE_UNVERIFIED", "演示数据目录未核验，拒绝执行。")


def _ratio(numerator: int, denominator: int) -> dict:
    return {"numerator": numerator, "denominator": denominator,
            "percent": round(100 * numerator / denominator, 1) if denominator else None}


def _idle() -> dict:
    return {"schema": SCHEMA, "stage": "IDLE", "message": "点击运行，导入固定需求并执行实际浏览器验收。",
            "target": "fixed_synthetic_static", "model_calls": 0,
            "run_attempts": 0, "max_run_attempts": _MAX_ATTEMPTS, "history_run_ids": [], "can_rerun": True,
            "project_id": None, "revision": None, "documents": [], "points": [], "cases": [],
            "counts": {"documents": 0, "functional_points": 0, "generated_cases": 0,
                       "pending_points": 0, "approved_cases": 0},
            "execution": {"run_id": None, "status": "NOT_RUN", "case_results": [], "observations": [], "evidence": []},
            "evaluation": {"basis": "FIXED_SYNTHETIC_GOLD", "expected_points": 4,
                "eligible_points": 3, "pending_points": 1, "generated_cases": 0,
                "correct_generated_cases": 0, "generation_accuracy": _ratio(0, 0),
                "requirement_coverage": _ratio(0, 4), "eligible_coverage": _ratio(0, 3),
                "unknown_points": 1}}


def _schema(conn) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS v62_demo_flow (singleton INTEGER PRIMARY KEY CHECK(singleton=1), record TEXT NOT NULL)")
    conn.commit()


def _load() -> dict | None:
    # Read-only status does not initialize a table in a previously untouched store.
    with closing(connect()) as c:
        if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='v62_demo_flow'").fetchone():
            return None
        row = c.execute("SELECT record FROM v62_demo_flow WHERE singleton=1").fetchone()
        if row is None:
            return None
        out = json.loads(row[0])
        if not isinstance(out, dict) or out.get("schema") != SCHEMA:
            error(409, "DEMO_QA_STATE_UNVERIFIED", "演示测试状态无法核验。")
        return out


def _claim() -> str | None:
    """One in-flight claim; rerun exact approved fixture, at most five attempts."""
    root = data_dir().resolve()
    with _REGISTER, closing(connect()) as c:
        _schema(c)
        with c:
            c.execute("BEGIN IMMEDIATE")
            existing = c.execute("SELECT record FROM v62_demo_flow WHERE singleton=1").fetchone()
            if existing is None:
                row = _idle()
                mode = "new"
            else:
                row = json.loads(existing[0])
                if row.get("schema") != SCHEMA or root in _PREPARING:
                    return None
                if row.get("run_attempts", 0) >= _MAX_ATTEMPTS:
                    return None
                run_id = row.get("execution", {}).get("run_id")
                if run_id and v2_runs._raw(c, run_id)["status"] in {"QUEUED", "RUNNING"}:
                    return None
                # An interrupted first preparation with no pinned cases must
                # never create a second project. Use a fresh isolated demo store.
                if not row.get("project_id") or not any(item.get("case_id") for item in row.get("cases", [])):
                    return None
                mode = "rerun"
            row.update(stage="PREPARING", can_rerun=False,
                       message="正在核验固定合成需求、快照与用例。",
                       run_attempts=row.get("run_attempts", 0)+1)
            row["execution"] = _idle()["execution"]
            row.pop("failure_kind", None)
            c.execute("INSERT INTO v62_demo_flow VALUES(1,?) ON CONFLICT(singleton) DO UPDATE SET record=excluded.record",
                      (json.dumps(row, ensure_ascii=False),))
            _PREPARING.add(root)
            return mode

def _persist(row: dict) -> None:
    with closing(connect()) as c, c:
        c.execute("UPDATE v62_demo_flow SET record=? WHERE singleton=1",
                  (json.dumps(row, ensure_ascii=False, allow_nan=False),))


def _signature(definition: dict, oracle: tuple) -> bool:
    """Exact independently authored action and expected outcome; no extra actions."""
    action, target, value, check_target, expected = oracle
    if definition.get("trace_policy") is not None:
        return False
    steps = definition.get("steps")
    assertions = definition.get("assertions")
    if not isinstance(steps, list) or len(steps) != 2 or not isinstance(assertions, list) or len(assertions) != 1:
        return False
    open_, act = steps
    check = assertions[0]
    return (open_.get("action") == "open" and open_.get("path") in (None, "/", "/index.html")
            and set(open_) <= {"step_id", "action", "path", "timeout_ms"}
            and set(act) <= {"step_id", "action", "target", "value", "timeout_ms"}
            and act.get("action") == action and act.get("target") == {"test_id": target}
            and act.get("value") == value
            and check.get("kind") == "text" and check.get("target") == {"test_id": check_target}
            and check.get("expected") == expected and check.get("step_id") in (None, act.get("step_id"))
            and set(check) <= {"assertion_id", "kind", "target", "expected", "step_id", "timeout_ms"})


def _prepare(row: dict) -> tuple[dict, list[dict]]:
    """Production import/parser/extractor/generator; validate against held gold."""
    from .v62_features import get_functional_points
    from .v62_cases import generate_ui_drafts

    project = v2_projects.create_revision({
        "name": "V6.2 内置合成测试：交互输入及保存", "mode": "static", "entry": "index.html",
        "files": [{"path": filename, "content": text} for filename, text in _FIXED_FILES.items()],
    })
    project_id, revision = project["project_id"], project["revision"]
    row.update(project_id=project_id, revision=revision)
    # No arbitrary project metadata, service registration, runtime commands, or
    # stale snapshots may become part of the synthetic authorization.
    if project["mode"] != "static" or project.get("service") is not None:
        raise ValueError("unexpected fixture mode")
    for filename, content in _FIXED_FILES.items():
        if v2_projects.read_snapshot_file(project_id, revision, filename) != content.encode("utf-8"):
            raise ValueError("fixture bytes mismatch")
    imported = knowledge_documents.import_documents(project_id, {
        "revision": revision, "files": [{"filename": _DOCUMENT_NAME,
            "content_base64": base64.b64encode(_DOCUMENT.encode("utf-8")).decode("ascii")}],
    })
    docs = imported["documents"]
    if len(docs) != 1:
        raise ValueError("unexpected fixed document count")
    doc = knowledge_documents.get_document(project_id, docs[0]["document_id"], docs[0]["version"])
    if doc.get("sha256") != hashlib.sha256(_DOCUMENT.encode("utf-8")).hexdigest():
        raise ValueError("fixed document bytes mismatch")
    segments = doc["segments"]
    exact_source = {seg["source"]["text"].strip(): seg for seg in segments}
    if set(exact_source) != set(GOLD) | {_REQ_UNKNOWN} or len(segments) != 4:
        raise ValueError("fixed specification paragraphs mismatch")
    row["documents"] = docs
    feature_result = get_functional_points(project_id, revision, doc["document_id"], doc["version"])
    points = feature_result["points"]
    row["points"] = points
    # Bind each extracted point to exact imported document reference. Point IDs
    # are generated by the extractor; no expected IDs are hard-coded.
    by_id = {point["point_id"]: point for point in points}
    by_ref = {json.dumps(seg["reference"], sort_keys=True): text for text, seg in exact_source.items()}
    profile = get_project_profile(project_id, revision)
    result = generate_ui_drafts(points, project, profile)
    drafts = result["drafts"]
    matches = set()
    approved = []
    rows = []
    refs = Counter(item.get("point_id") for item in drafts)
    for item in drafts:
        point_id = item.get("point_id")
        definition = item.get("definition") or {}
        ref = item.get("doc_ref")
        text = by_ref.get(json.dumps(ref, sort_keys=True)) if isinstance(ref, dict) else None
        point = by_id.get(point_id)
        point_ref = point.get("doc_ref") if point else None
        match = (text in GOLD and refs[point_id] == 1 and point is not None and point_ref == ref
                 and definition.get("project_id") == project_id and text not in matches
                 and _signature(definition, GOLD[text]))
        out = {**item, "title": definition.get("title", "用例草稿"), "gold_match": bool(match),
               "review_state": "not_approved", "case_id": None, "case_version": None}
        if match:
            matches.add(text)
            # Only fixed benchmark assertions with exact doc content/selector
            # gold receive synthetic fixture approval. Never use this mechanism
            # for a personal project; it is a fixture-only authored review.
            req = v2_knowledge.create_requirement(project_id, {
                "revision": revision, "title": definition["title"],
                "source": exact_source[text]["source"],
                "expected": GOLD[text][4],
                "scope": "仅内置固定合成交互测试，不涉及个人项目或真实服务。",
            })
            req = v2_knowledge.review_requirement(project_id, req["requirement_id"], {
                "requirement_version": req["requirement_version"]}, "approved")
            req_ref = v2_knowledge.requirement_reference(req["requirement_id"], req["requirement_version"])
            fixed = {**definition, "requirement_refs": [req_ref],
                "oracle_source": {"kind": "fixed_synthetic_document", "source": "固定独立合成需求",
                                  "reference": req_ref}}
            case = v2_cases.create_case(fixed)
            case = v2_cases.case_approve(case["case_id"], {"case_version": case["case_version"]})
            approved.append(case)
            out.update(case_id=case["case_id"], case_version=case["case_version"],
                       review_state="approved_fixed_synthetic", definition=fixed)
        rows.append(out)

    row["cases"] = rows
    row["pending"] = result["pending"]
    row["counts"] = {"documents": len(docs), "functional_points": len(points),
        "generated_cases": len(drafts), "pending_points": len(result["pending"]),
        "approved_cases": len(approved)}
    row["evaluation"].update(
        generated_cases=len(drafts), correct_generated_cases=len(matches),
        pending_points=len(result["pending"]), unknown_points=1,
        generation_accuracy=_ratio(len(matches), len(drafts)),
        requirement_coverage=_ratio(len(matches), 4), eligible_coverage=_ratio(len(matches), 3),
        note="正确性只比较固定需求的实际生成动作、独立预期及来源；未执行/失败不等于生成错误。"
    )
    return row, approved


def _reverify(row: dict) -> list[dict]:
    """Reuse only the immutable fixed synthetic snapshot and approved case versions."""
    project_id, revision = row["project_id"], row["revision"]
    project = v2_projects.get_revision(project_id, revision)
    if (project.get("mode") != "static" or project.get("service") is not None
            or {item["path"] for item in project["files"]} != set(_FIXED_FILES)):
        raise ValueError("fixture binding mismatch")
    if any(v2_projects.read_snapshot_file(project_id, revision, filename) != value.encode("utf-8")
           for filename, value in _FIXED_FILES.items()):
        raise ValueError("fixture bytes mismatch")
    documents = row["documents"]
    if len(documents) != 1:
        raise ValueError("fixed document mismatch")
    doc = knowledge_documents.get_document(project_id, documents[0]["document_id"], documents[0]["version"])
    if doc.get("sha256") != hashlib.sha256(_DOCUMENT.encode("utf-8")).hexdigest():
        raise ValueError("fixed document bytes mismatch")
    exact = {seg["source"]["text"].strip():seg for seg in doc["segments"]}
    if set(exact) != set(GOLD) | {_REQ_UNKNOWN} or len(doc["segments"]) != 4 or doc.get("revision") != revision:
        raise ValueError("fixed requirement scope mismatch")
    by_ref = {json.dumps(seg["reference"], sort_keys=True): text for text,seg in exact.items()}
    seen, approved = set(), []
    for item in row["cases"]:
        if not item.get("case_id") or item.get("gold_match") is not True:
            continue
        text = by_ref.get(json.dumps(item.get("doc_ref"), sort_keys=True))
        if text not in GOLD or text in seen:
            raise ValueError("repeated or unknown gold reference")
        seen.add(text)
        case = v2_cases.get_case(item["case_id"],item["case_version"])
        if (case.get("review_state") != "approved" or case.get("project_id") != project_id
                or any(case.get(key) != value for key,value in item["definition"].items())
                or not _signature(case,GOLD[text])):
            raise ValueError("approved case definition mismatch")
        refs = case.get("requirement_refs",[])
        parsed = v2_knowledge.parse_requirement_ref(refs[0]) if len(refs) == 1 else None
        if parsed is None:
            raise ValueError("approved requirement reference mismatch")
        req = v2_knowledge.get_requirement(project_id,*parsed)
        if (req.get("review_state") != "approved" or req.get("revision") != revision
                or req.get("source") != exact[text]["source"] or req.get("expected") != GOLD[text][4]):
            raise ValueError("approved requirement mismatch")
        approved.append(case)
    if not approved or len({case["case_id"] for case in approved}) != len(approved):
        raise ValueError("fixed approved cases unavailable")
    return approved

def _view(row: dict) -> dict:
    run_id = row["execution"].get("run_id")
    if not run_id:
        with _REGISTER:
            active_preparing = data_dir().resolve() in _PREPARING
        if row["stage"] == "PREPARING" and not active_preparing:
            row.update(stage="BLOCKED", message="上次准备中断，未获得可核验运行。")
        row["can_rerun"] = (not active_preparing and row.get("run_attempts",0) < _MAX_ATTEMPTS
            and (row["stage"] == "IDLE" or any(item.get("case_id") for item in row.get("cases",[]))))
        if row["stage"] == "BLOCKED" and not row["can_rerun"]:
            row["message"] += " 请使用新的隔离演示数据目录；不清除旧历史。"
        return row
    # The production getter independently revalidates every evidence item.
    run = v2_runs.get_run(run_id, include_ledger=False)
    if (run["project_id"], run["revision"], run.get("mode")) != (row["project_id"], row["revision"], "static"):
        error(409, "DEMO_QA_RUN_UNVERIFIED", "演示运行不属于固定合成快照。")
    run_cases = run.get("cases", [])
    observations = run.get("observations", [])
    ev = [{**item, "url": f"/api/v2/runs/{run_id}/evidence/{item['evidence_id']}"}
          for item in run.get("evidence", []) if item.get("available") is True]
    row["execution"] = {"run_id": run_id, "status": run["status"], "case_results": run_cases,
                        "observations": observations, "evidence": ev,
                        "case_status_counts": dict(Counter(item["status"] for item in run_cases)),
                        "run_detail_url": f"/api/v2/runs/{run_id}"}
    active = run["status"] in ("QUEUED", "RUNNING")
    row["can_rerun"] = not active and row.get("run_attempts",0) < _MAX_ATTEMPTS
    row["stage"] = run["status"] if active else ("BLOCKED" if run["status"] in ("BLOCKED", "UNVERIFIED", "CANCELLED") else "COMPLETE")
    row["message"] = ("正在真实执行浏览器用例…" if active else
        "浏览器运行未能完成或核验，请查看真实状态。" if row["stage"] == "BLOCKED" else
        "真实执行完成。用例生成正确率与被测程序通过率相互独立。")
    return row


@router.get("/status")
def status(request: Request) -> dict:
    _guard(request)
    return _view(_load() or _idle())


@router.post("/run")
async def run(request: Request, payload: dict = Body(...)) -> dict:
    _guard(request, write=True)
    if payload != {}:
        error(422, "DEMO_QA_INVALID_INPUT", "固定测试只接收空对象，不允许指定目标、命令、文件或项目。")
    claim = _claim()
    if claim is None:
        return _view(_load() or _idle())
    data = _load() or _idle()
    persist_data = True
    try:
        if claim == "new":
            data, cases = await asyncio.to_thread(_prepare, data)
        else:
            cases = await asyncio.to_thread(_reverify, data)
        if cases:
            r = await v2_runs.create_run(data["project_id"], data["revision"],
                [c["case_id"] for c in cases],
                {c["case_id"]: c["case_version"] for c in cases},
                getattr(request.app.state, "capacity", None))
            data["execution"].update(run_id=r["run_id"], status=r["status"])
            data.setdefault("history_run_ids", []).append(r["run_id"])
            data.update(stage="QUEUED", message="固定合成用例已排队；正在实际运行 Playwright。")
        else:
            data.update(stage="BLOCKED", message="没有符合独立金标准的生成用例，未启动浏览器。")
    except asyncio.CancelledError:
        # A cancelled worker thread may still finish its fixed preparation;
        # never persist its partial mutable objects or falsely report a run.
        persist_data = False
        raise
    except Exception as exc:
        data.update(stage="BLOCKED", message="需求、草稿或实际运行准备失败，未伪造任何成功指标。",
                    failure_kind=type(exc).__name__)
    finally:
        with _REGISTER:
            try:
                if persist_data:
                    _persist(data)
            finally:
                _PREPARING.discard(data_dir().resolve())
    return _view(data)