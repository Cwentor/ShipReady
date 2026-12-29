"""Role01 public fixture; actual sandboxed browser, mock adapter ONLY when labeled."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from unittest.mock import patch
import pytest
import httpx
from fastapi.testclient import TestClient

from shipready.api import create_app
from shipready import local_analysis as la, problem_advice as pa, sol
from test_model_document_policy_v5 import document_metadata, MARKER

pytestmark = pytest.mark.skipif(not os.environ.get("SHIPREADY_CHROMIUM_EXECUTABLE"),
                               reason="explicit sandboxed Chromium executable required")


def test_readonly_navigation_retest_and_scopes(tmp_path,monkeypatch):
    monkeypatch.setenv("SHIPREADY_LIVE_ENABLED","0")
    monkeypatch.setenv("SHIPREADY_REQUIRE_BROWSER","1")
    app=create_app(data_dir=tmp_path)
    # Root registers this router for the integrated candidate. Standalone role
    # worktree has no ownership of shared api.py.
    if not any(getattr(r,"path",None)=="/api/v2/runs/{run_id}/problem-advice" for r in app.routes):
        app.include_router(pa.router,prefix="/api/v2")
        app.router.routes.insert(0,app.router.routes.pop())
    with TestClient(app,base_url="http://127.0.0.1",client=("127.0.0.1",40000)) as client:
        def req(method,path,payload=None,status=200):
            r=client.request(method,"/api/v2"+path,**({"json":payload} if payload is not None else {}))
            assert r.status_code==status,(path,r.text[:1600])
            return r.json()
        def wait(run):
            for _ in range(300):
                row=req("GET","/runs/"+run["run_id"])
                if row["status"] not in ("RUNNING","QUEUED"):return row
                time.sleep(.1)
            pytest.fail("browser run did not finish")
        def files(operator):
            return [{"path":"index.html","content":'<main><button type="button" data-testid="go">Compute</button><output data-testid="total">0</output><output data-testid="control">stable</output></main><script src="app.js"></script>'},
                    {"path":"app.js","content":f'function subtotal(price, qty) {{\n  return price {operator} qty;\n}}\ndocument.querySelector(\'[data-testid="go"]\').addEventListener("click",()=>{{ document.querySelector(\'[data-testid="total"]\').textContent=String(subtotal(200,3)); }});'}]
        bad=req("POST","/projects/import",{"name":"Public navigation synthetic fixture","mode":"static","entry":"index.html","files":files("+")},201)
        pid=bad["project_id"]
        def case(name,target,expected):
            row=req("POST","/cases",{"project_id":pid,"title":name,"requirement_refs":["independent-approved-rule"],
                "steps":[{"action":"open","step_id":"open"},{"action":"click","step_id":"go","target":{"test_id":"go"}}],
                "assertions":[{"kind":"text","step_id":"go","target":{"test_id":target},"expected":expected}],
                "oracle_source":"Independent public operator criterion: 200 multiplied by 3 is 600, control is stable."},201)
            return req("POST",f"/cases/{row['case_id']}/approve",{})
        first=case("Subtotal","total","600")
        control=case("Unrelated control","control","stable")
        ids=[first["case_id"],control["case_id"]]
        def execute(p):
            return wait(req("POST","/runs",{"project_id":pid,"revision":p["revision"],"case_ids":ids},202))
        baseline=execute(bad)
        assert baseline["status"]=="FAIL",baseline
        path="/runs/"+baseline["run_id"]+"/problem-advice"
        with patch.object(la,"request_local") as forbidden:
            result=req("GET",path)
            forbidden.assert_not_called()
        assert result["model_calls"]==0 and len(result["problems"])==1,result
        problem=result["problems"][0]
        assert problem["case_id"]==first["case_id"] and problem["status"]=="OBSERVED_ONLY"
        assert problem["facts"] and "203" in problem["facts"][0]["text"] and "600" in problem["facts"][0]["text"]
        assert not problem["business_failure_verified"],"unbound knowledge is not an approved business rule"
        assert problem["candidates"] and len(problem["candidates"])<=3,problem
        assert all(c["candidate_only"] and c["evidence_ids"] for c in problem["candidates"])
        assert problem["retest"]["status"]=="NOT_RUN"
        assert all(s["before"] is None and s["after"] is None and s["applied"] is False for s in problem["suggestions"])
        req("GET",path+"?project_id=other",status=404)
        req("GET",path+"?revision=other",status=404)
        req("GET",path+"?case_id=unknown",status=404)
        req("GET",path+"?retest_run_id="+baseline["run_id"],status=422)
        # Mock transport explicitly labeled. Real API validation, receipt and
        # model-disabled navigation of accepted history; no actual model call.
        env={"SHIPREADY_LIVE_ENABLED":"1","SHIPREADY_API_BASE_URL":"http://127.0.0.1:11434/v1",
             "SHIPREADY_MODEL_ALLOW_LOOPBACK_HTTP":"1","SHIPREADY_MODEL":la.MODEL,
             "SHIPREADY_MODEL_MAX_TOKENS":"896","SHIPREADY_MODEL_API_KEY":"synthetic-only-test",
             "SHIPREADY_API_KEY":"synthetic-only-test","SHIPREADY_MODEL_TIMEOUT_S":"2","SHIPREADY_MODEL_TOKEN_FIELD":"max_tokens"}
        original=la.request_local
        calls=[]
        def simulated(request):
            calls.append(1)
            payload=json.loads(request.content)
            data=json.loads(payload["messages"][1]["content"])
            ref=next(x for x in data["source_refs"] if x["symbol"]=="subtotal")
            output={"suggestions":[{"source_ref_id":ref["ref_id"],"evidence_ids":[x["id"] for x in data["evidence"]],
                "change":"Synthetic test suggestion: use price multiplied by quantity.",
                "before":"return price + qty;","after":"return price * qty;","side_effects":["Recheck the control."],
                "retest_case_ids":[x["case_id"] for x in data["related_cases"]]}],"limitations":[]}
            return httpx.Response(200,json={"choices":[{"message":{"content":json.dumps(output)},"finish_reason":"stop"}],
                                           "usage":{"prompt_tokens":120,"completion_tokens":60}})
        async def adapter(settings,task,data,**kwargs):
            return await original(settings,task,data,transport=httpx.MockTransport(simulated),**kwargs)
        request={"project_id":pid,"revision":bad["revision"],"run_id":baseline["run_id"],"case_id":first["case_id"],"task":"T4"}
        with patch.dict(os.environ,env),patch.object(la,"request_local",side_effect=adapter):
            req("PUT",f"/projects/{pid}/analysis-authorization",{"authorized":True})
            preview=req("POST","/analysis/preview",request)
            assert preview["status"]=="ready",preview
            job=req("POST","/analysis",{**request,"preview_digest":preview["preview_digest"]},202)
            for _ in range(100):
                job=req("GET","/analysis/"+job["job_id"])
                if job["status"] not in {"queued","running"}:break
                time.sleep(.05)
            assert job["status"]=="complete",job
            req("PUT",f"/projects/{pid}/analysis-authorization",{"authorized":False})
        assert len(calls)==1
        repeated=execute(bad)
        assert repeated["status"]=="FAIL"
        repeated_advice=req("GET","/runs/"+repeated["run_id"]+"/problem-advice")["problems"][0]
        assert all(s["kind"]!="VALIDATED_MODEL_ADVICE" for s in repeated_advice["suggestions"]),"accepted advice must not cross runs"
        with patch.object(la,"request_local") as forbidden:
            known=req("GET",path)["problems"][0]
            forbidden.assert_not_called()
        saved=[s for s in known["suggestions"] if s["kind"]=="VALIDATED_MODEL_ADVICE"]
        assert len(saved)==1 and saved[0]["job_id"]==job["job_id"],known
        assert not saved[0]["applied"] and known["retest"]["status"]=="NOT_RUN"
        # Child revision explicitly imported by this public fixture, not by
        # the product advice projection. It was actually re-executed.
        child=req("POST",f"/projects/{pid}/revisions",{"mode":"static","entry":"index.html",
            "parent_revision":bad["revision"],"files":files("*")},201)
        current=execute(child)
        assert current["status"]=="PASS",current
        assert req("GET","/runs/"+current["run_id"]+"/problem-advice")["problems"]==[],"old advice must not follow a new run"
        measured=req("GET",path+"?retest_run_id="+current["run_id"])["problems"][0]["retest"]
        assert measured["status"]=="VERIFIED_ISOLATED_COMPARISON" and measured["patch_bound"],measured
        assert not measured["semantic_correctness_verified"]
        no_patch=req("GET","/runs/"+repeated["run_id"]+"/problem-advice?retest_run_id="+current["run_id"])["problems"][0]["retest"]
        assert no_patch["status"]=="VERIFIED_ISOLATED_COMPARISON" and not no_patch["patch_bound"]
        assert not no_patch["semantic_correctness_verified"]
        assert {r["classification"] for r in measured["case_results"]}=={"FAIL_TO_PASS","UNCHANGED_PASS"},measured
        assert all(r["baseline_evidence_ids"] and r["current_evidence_ids"] for r in measured["case_results"])
        another=execute(child)
        req("GET","/runs/"+current["run_id"]+"/problem-advice?retest_run_id="+another["run_id"],status=409)
        # Integrated candidate uses the real role03 upload API. In the isolated
        # role01 worktree use its exact metadata fixture and label the seam.
        if any(getattr(r,"path","")=="/api/v2/knowledge/projects/{project_id}/documents/import" for r in app.routes):
            import base64
            req("POST",f"/knowledge/projects/{pid}/documents/import",{"revision":child["revision"],
                "files":[{"filename":MARKER+".txt","content_base64":base64.b64encode(MARKER.encode()).decode()}]},201)
        else:
            document_metadata(tmp_path,pid)
        with patch.dict(os.environ,env),patch.dict(os.environ,{"SHIPREADY_SOL_AGENT_ENABLED":"1"}), \
             patch.object(sol,"enabled",return_value=True),patch.object(la,"request_local") as local,patch.object(sol,"request_sol") as cli:
            req("PUT",f"/projects/{pid}/analysis-authorization",{"authorized":True})
            for task in ("T3","T4","T5"):
                request_private={**request,"task":task}
                if task=="T5":request_private.pop("case_id")
                for provider in ("local","sol","sol_agent"):
                    route="/analysis/agent/preview" if provider=="sol_agent" else "/analysis/preview"
                    preview=req("POST",route,{**request_private,"provider":provider,"cloud_consent":True})
                    assert preview["input_bytes"]==0 and preview["model_input"]=={} and MARKER not in json.dumps(preview)
                    if provider=="sol_agent":
                        assert preview["status"]=="blocked" and preview["system_prompt"]==""
                        created=req("POST","/analysis/agent/jobs",{**request_private,"provider":provider,
                            "cloud_consent":True,"preview_digest":preview["preview_digest"]},202)
                        assert "claim_capability" not in created and created["platform_model_calls"]==0
                    else:
                        assert preview["document_local_only"] and preview["input"]=={}
                        created=req("POST","/analysis",{**request_private,"provider":provider,
                            "cloud_consent":True,"preview_digest":preview["preview_digest"]},202)
                        assert created["calls"]==0
            local.assert_not_called();cli.assert_not_called()
        # Corrupt a measured evidence file *only in this temp test directory*.
        failed=next(o for o in baseline["observations"] if o["status"]=="FAIL")
        evidence=next(e for e in baseline["evidence"] if e["evidence_id"] in failed["evidence_ids"] and e["kind"]=="observation")
        (Path(tmp_path)/"v2-evidence"/baseline["run_id"]/evidence["filename"]).write_bytes(b"tampered public fixture")
        assert req("GET",path)["problems"]==[]
