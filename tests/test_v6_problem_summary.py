"""Actual local synthetic fixture and mock-only saved AI opinion regression."""
from __future__ import annotations

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from shipready.api import create_app
from shipready import local_analysis as la, sol, v6_problem_summary as summary
from test_v6_model_profile import req, OFF, LOCAL, save, authorize, preview, submit, wait
from test_v2_scenarios import target, inventory, http_oracle, queue, terminal, service
from test_oracle_ledger_next import make_rule, review, generated
from qa.runtime.harness import case


@pytest.fixture
def client(tmp_path,monkeypatch):
    for key,val in OFF.items():monkeypatch.setenv(key,val)
    monkeypatch.setenv("SHIPREADY_DATA_DIR",str(tmp_path))
    monkeypatch.setenv("SHIPREADY_REQUIRE_BROWSER","1")
    app=create_app(data_dir=tmp_path)
    # Root registers this route in integration; this standalone copy does not
    # edit shared api.py. Test actual HTTP route and normal auth middleware.
    path="/api/v6/runs/{run_id}/problem-summary"
    if path not in app.openapi()["paths"]:
        app.include_router(summary.router)
        app.router.routes.insert(0,app.router.routes.pop())
    with TestClient(app,base_url="http://127.0.0.1",client=("127.0.0.1",32123)) as c:
        yield c


def cards(c,r):
    return req(c,"GET",f"/api/v2/runs/{r['run_id']}/problem-cards")["cards"]


def url(r,p,**query):
    return f"/api/v6/runs/{r['run_id']}/problem-summary?problem_id={p['problem_id']}"+"".join(
        f"&{k}={v}" for k,v in query.items())


def read(c,r,p,**query):
    with patch.object(la,"request_local") as local,patch.object(la,"request_api") as api,patch.object(sol,"request_sol") as cli,patch.object(sol,"login_status") as login:
        result=req(c,"GET",url(r,p,**query))
        local.assert_not_called();api.assert_not_called();cli.assert_not_called();login.assert_not_called()
    assert result["schema"]==summary.SCHEMA and result["model_calls"]==result["ai"]["new_model_calls"]==0
    assert not result["runtime_root_cause_confirmed"] and not result["auto_apply"] and not result["auto_execute"]
    assert not result["regression"]["auto_execute"]
    return result


def test_actual_approved_failure_and_damaged_evidence(client,tmp_path):
    with service() as (registered,seen):
        p=target(client,mode="service",service=registered);inventory(client,p)
        oracle=http_oracle()
        oracle["plans"][0]["vectors"][0]["expected"]["slots"]=4
        requirement=make_rule(client,p,oracle);review(client,p,requirement)
        approved=generated(client,p,True)
        r=terminal(client,queue(client,p,[approved],isolate=True))
        card,=[x for x in cards(client,r) if x["status_group"]=="CONFIRMED"]
        before=(tmp_path/"v6-judgments.sqlite3").exists()
        s=read(client,r,card,project_id=p["project_id"],revision=p["revision"])
        assert s["evidence_grade"]["level"]=="VERIFIED_FAILURE",s
        assert s["severity"]["level"]=="UNASSESSED" and s["review_priority"]["level"]=="HIGH"
        assert s["phenomenon"]["expected_text"]=="4" and s["phenomenon"]["actual_text"]=="3",s
        assert s["phenomenon"]["difference_text"]=="少 1" and s["phenomenon"]["measured"]
        assert s["reproduction_steps"] and s["evidence"] and not s["model_opinions"],s
        assert s["retest"]["status"]=="NOT_RUN" and s["unknowns"]
        assert not s["suggestions"][0]["applied"] and all(x["before"] is None and x["after"] is None for x in s["suggestions"])
        assert s["judgment"]["decision"]=="PENDING" and not s["judgment"]["alters_evidence"]
        assert (tmp_path/"v6-judgments.sqlite3").exists()==before==False
        req(client,"GET",url(r,card,project_id="different"),status=404)
        req(client,"GET",url(r,card,revision="different"),status=404)
        req(client,"GET",url(r,card,retest_run_id=r["run_id"]),status=422)
        assert client.get(url(r,card),headers={"Origin":"http://not-local.invalid"}).status_code==403
        assert client.get(url(r,card),headers={"X-Forwarded-For":"127.0.0.1"}).status_code==403
        judgment_path=f"/api/v6/projects/{p['project_id']}/revisions/{p['revision']}/judgments/{card['problem_id']}"
        req(client,"PUT",judgment_path,{"run_id":r["run_id"],"decision":"CONFIRMED","note":"合成演示人工备注","base_version":0})
        judged=read(client,r,card)
        assert judged["judgment"]["decision"]=="CONFIRMED" and judged["judgment"]["version"]==1
        assert judged["evidence_grade"]==s["evidence_grade"] and judged["severity"]==s["severity"]
        assert judged["phenomenon"]==s["phenomenon"]
        e=next(e for e in r["evidence"] if e["assertion_id"]==card["assertion_id"] and e["kind"]=="api_observation")
        (tmp_path/"v2-evidence"/r["run_id"]/e["filename"]).write_bytes(b"tampered synthetic evidence")
        damaged=client.get(url(r,card))
        assert damaged.status_code==404 or damaged.status_code==200 and (
            damaged.json()["evidence_grade"]["level"]=="UNVERIFIED" and not damaged.json()["suggestions"]
            and not damaged.json()["phenomenon"]["measured"]),damaged.text
        assert seen==["/api/slots/sample-1"]


def test_actual_http_error_does_not_establish_business_defect(client):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*_):pass
        def do_GET(self):
            self.send_response(503);self.send_header("Content-Length","0");self.end_headers()
    server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        p=target(client,mode="service",service={
            "base_url":f"http://127.0.0.1:{server.server_port}","path_prefix":"/api","allowed_methods":["GET"],"authorized":True})
        c=case(client,p["project_id"],"Provisional API response",
               [{"action":"api","method":"GET","path":"/api/check"}],[{"kind":"api_status","expected":200}],["unconfirmed requirement"])
        r=terminal(client,queue(client,p,[c],isolate=True))
        observed=[x for x in cards(client,r) if x["assertion_id"].startswith("event:")]
        assert observed
        s=read(client,r,observed[0])
        assert s["evidence_grade"]["level"]=="VERIFIED_OBSERVATION" and s["severity"]["level"]=="UNASSESSED",s
        assert s["phenomenon"]["actual_text"]=="HTTP 503" and not s["phenomenon"]["expectation_known"],s
        assert "需确认" in s["phenomenon"]["text"] and not s["runtime_root_cause_confirmed"]
    finally:
        server.shutdown();server.server_close();thread.join(5)


@pytest.mark.skipif(not os.getenv("SHIPREADY_CHROMIUM_EXECUTABLE"),reason="explicit sandboxed Chromium required")
def test_browser_history_opinion_and_explicit_retest(client,tmp_path):
    def files(operator):
        return [{"path":"index.html","content":'<main><button type="button" data-testid="go">Compute</button><output data-testid="total">0</output><output data-testid="control">stable</output></main><script src="app.js"></script>'},
                {"path":"app.js","content":f'function subtotal(price, qty) {{\n  return price {operator} qty;\n}}\ndocument.querySelector(\'[data-testid="go"]\').addEventListener("click",()=>{{ document.querySelector(\'[data-testid="total"]\').textContent=String(subtotal(200,3)); }});'}]
    p=req(client,"POST","/api/v2/projects/import",{"name":"Public summary fixture","mode":"static","entry":"index.html","files":files("+")},201)
    def scenario(title,target_id,expected):
        return case(client,p["project_id"],title,[{"action":"open","step_id":"open"},{"action":"click","step_id":"go","target":{"test_id":"go"}}],
            [{"kind":"text","step_id":"go","target":{"test_id":target_id},"expected":expected}],["unbound-independent-public-criterion"])
    first=scenario("Subtotal","total","600");control=scenario("Unchanged control","control","stable")
    r=terminal(client,queue(client,p,[first,control],isolate=True))
    card,=[x for x in cards(client,r) if x["case_id"]==first["case_id"]]
    initial=read(client,r,card)
    assert initial["phenomenon"]["expected_text"]=="600" and initial["phenomenon"]["actual_text"]=="203",initial
    assert initial["evidence_grade"]["level"]=="VERIFIED_OBSERVATION" and initial["source_candidates"],initial
    assert all(x["candidate_only"] and not x["root_cause_verified"] for x in initial["source_candidates"])
    assert initial["possible_causes"] and all(not c["root_cause_verified"] for c in initial["possible_causes"])
    assert initial["impacts"] and all(x["candidate_only"] and not x["runtime_execution_confirmed"] for x in initial["impacts"])
    assert all(x["source_ref_id"] in {r["ref_id"] for r in initial["source_candidates"]} for x in initial["impacts"])
    assert set(initial["regression"])=={"original","precise","expanded","auto_execute"}
    assert all(x["before"] is None and x["after"] is None for x in initial["suggestions"])
    assert not initial["model_opinions"]
    # Explicit simulation only: one existing strict local adapter exchange with
    # httpx.MockTransport. No model provider is contacted in this test.
    mock_calls=[];original=la.request_local
    def simulated(request):
        mock_calls.append(1);payload=json.loads(request.content);data=json.loads(payload["messages"][1]["content"])
        ref=next(x for x in data["source_refs"] if x["symbol"]=="subtotal")
        output={"suggestions":[{"source_ref_id":ref["ref_id"],"evidence_ids":[x["id"] for x in data["evidence"]],
                "change":"合成测试建议：按单价乘数量计算。","before":"return price + qty;","after":"return price * qty;",
                "side_effects":["检查原有计算控制用例。"],"retest_case_ids":[x["case_id"] for x in data["related_cases"]]}],"limitations":[]}
        return httpx.Response(200,json={"choices":[{"message":{"content":json.dumps(output)},"finish_reason":"stop"}],
                                        "usage":{"prompt_tokens":120,"completion_tokens":60}})
    async def adapter(settings,task,data,**kwargs):
        return await original(settings,task,data,transport=httpx.MockTransport(simulated),**kwargs)
    env={**LOCAL,"SHIPREADY_MODEL_MAX_TOKENS":"896"}
    body={"project_id":p["project_id"],"revision":p["revision"],"run_id":r["run_id"],"case_id":first["case_id"],"task":"T4","provider":"local"}
    with patch.dict(os.environ,env),patch.object(la,"request_local",side_effect=adapter):
        save(client,p,"LOCAL_QWEN");authorize(client,p)
        pv=preview(client,body);assert pv["status"]=="ready",pv
        job=wait(client,submit(client,body,pv));assert job["status"]=="complete",job
        authorize(client,p,False)
    assert len(mock_calls)==1
    s=read(client,r,card)
    advice,=[x for x in s["suggestions"] if x["kind"]=="VALIDATED_MODEL_ADVICE"]
    assert advice["job_id"]==job["job_id"] and advice["before"]=="return price + qty;" and advice["after"]=="return price * qty;",s
    assert advice["risk"] and not advice["applied"] and not advice["semantic_correctness_verified"]
    opinion,=s["model_opinions"]
    assert opinion["advisory_only"] and not opinion["observed_fact"] and opinion["original_status"]=="AVAILABLE",opinion
    assert opinion["original_model_opinion"]["digest"]==job["original_model_opinion"]["digest"]
    assert s["phenomenon"]==initial["phenomenon"] and s["severity"]==initial["severity"]
    assert s["retest"]["status"]=="NOT_RUN"
    # A source reference that cannot be re-opened now cannot support a patch.
    from shipready import v2_source
    with patch.object(v2_source,"get_source_detail",side_effect=OSError("synthetic source lost")):
        unavailable=read(client,r,card)
    assert not unavailable["model_opinions"] and not unavailable["source_candidates"]
    assert all(x["before"] is None and x["after"] is None for x in unavailable["suggestions"])
    save(client,p,"OFFLINE",version=1)
    off=read(client,r,card)
    assert off["model_opinions"]==s["model_opinions"] and off["ai"]["channel"]=="OFFLINE"
    repeated=terminal(client,queue(client,p,[first,control],isolate=True))
    card2,=[x for x in cards(client,repeated) if x["case_id"]==first["case_id"]]
    assert not read(client,repeated,card2)["model_opinions"]
    req(client,"GET",url(repeated,card),status=404)
    child=req(client,"POST",f"/api/v2/projects/{p['project_id']}/revisions",{"mode":"static","entry":"index.html","parent_revision":p["revision"],"files":files("*")},201)
    current=terminal(client,queue(client,child,[first,control],isolate=True))
    assert current["status"]=="PASS",current
    checked=read(client,r,card,retest_run_id=current["run_id"])
    assert checked["retest"]["status"]=="VERIFIED_ISOLATED_COMPARISON" and checked["retest"]["patch_bound"],checked
    assert not checked["retest"]["semantic_correctness_verified"]
    assert {x["classification"] for x in checked["retest"]["case_results"]}=={"UNCHANGED_PASS","FAIL_TO_PASS"}
    assert not read(client,repeated,card2,retest_run_id=current["run_id"])["retest"]["patch_bound"]
    e=next(x for x in r["evidence"] if x["case_id"]==first["case_id"] and x["kind"]=="observation" and x["assertion_id"]==card["assertion_id"])
    (tmp_path/"v2-evidence"/r["run_id"]/e["filename"]).write_bytes(b"invalid synthetic artifact")
    damaged=client.get(url(r,card))
    assert damaged.status_code==404 or damaged.status_code==200 and not damaged.json()["model_opinions"],damaged.text


def test_projection_rejects_wrong_scope_and_original_opinion_refs():
    with pytest.raises(Exception) as e:
        summary.project_summary({"project_id":"p1","revision":"v1","run_id":"r1"},
                                {"project_id":"p2","revision":"v1","run_id":"r1"})
    assert getattr(e.value,"status_code",None)==404
    valid={"facts":[{"text":"示例", "evidence_ids":["E1"]}],"hypotheses":[],"limitations":[]}
    assert summary._original_scope(valid,{"E1"},{"S1"})
    assert not summary._original_scope({**valid,"facts":[{"text":"异范围", "evidence_ids":["E2"]}]},{"E1"},{"S1"})
    assert not summary._original_scope({**valid,"hypotheses":[{"cause":"候选","evidence_ids":["E1"],"source_ref_ids":["S2"]}]},{"E1"},{"S1"})
    with patch("shipready.v6_model_profile._public") as profile:
        demo=summary._ai_state("p",True,0)
        profile.assert_not_called()
    assert demo["channel"]=="OFFLINE" and not demo["model_status"]
