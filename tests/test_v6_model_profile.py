"""Explicit V6 routing; all provider actions here are mocked or absent."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, closing
import json
import os
import sqlite3
from threading import Event
import time
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from shipready.api import create_app
from shipready import local_analysis as la, v2_analysis as analysis, sol, v2_model_status
from shipready import v6_model_profile as profile
from shipready.model_gateway import GatewayError

OFF={"SHIPREADY_LIVE_ENABLED":"0","SHIPREADY_ENABLE_SOL":"0","SHIPREADY_SOL_AGENT_ENABLED":"0"}
LOCAL={"SHIPREADY_LIVE_ENABLED":"1","SHIPREADY_API_BASE_URL":"http://127.0.0.1:11434/v1",
       "SHIPREADY_API_KEY":"synthetic-key-not-for-project", "SHIPREADY_MODEL":la.MODEL,
       "SHIPREADY_MODEL_ALLOW_LOOPBACK_HTTP":"1","SHIPREADY_MODEL_TOKEN_FIELD":"max_tokens",
       "SHIPREADY_MODEL_MAX_TOKENS":"512","SHIPREADY_MODEL_TIMEOUT_S":"2"}
API={**LOCAL,"SHIPREADY_API_BASE_URL":"https://configured-model.example.invalid/v1",
     "SHIPREADY_MODEL":"generic-configured-model","SHIPREADY_MODEL_TOKEN_FIELD":"max_completion_tokens"}
ANSWER={"rules":[{"passage_ids":["P1"],"condition":"","action":"保存","expected":"独立合计"}],
        "conflicts":[],"limitations":[]}


@pytest.fixture
def client(tmp_path,monkeypatch):
    for k,v in OFF.items():monkeypatch.setenv(k,v)
    monkeypatch.setenv("SHIPREADY_DATA_DIR",str(tmp_path))
    app=create_app(data_dir=tmp_path)
    # Standalone role copy: root owns API registration. Integrated QA exercises
    # the actual registered V6 route, no duplicate router.
    if "/api/v6/projects/{project_id}/model-profile" not in app.openapi()["paths"]:
        app.include_router(profile.router)
        app.router.routes.insert(0,app.router.routes.pop())
    with TestClient(app,base_url="http://127.0.0.1",client=("127.0.0.1",32123)) as c:
        yield c


def req(client,method,path,data=None,status=200):
    r=client.request(method,path,**({"json":data} if data is not None else {}))
    assert r.status_code==status,(method,path,r.text[:1500])
    return r.json()


def create(client,name="Public synthetic V6 routing fixture"):
    return req(client,"POST","/api/v2/projects/import",{"name":name,"mode":"source",
        "files":[{"path":"app.js","content":"export const total = 9;"}]},201)


def url(p):return f"/api/v6/projects/{p['project_id']}/model-profile"


def save(client,p,channel,network="LOCAL_ONLY",version=0,status=200):
    return req(client,"PUT",url(p),{"channel":channel,"network_policy":network,"expected_version":version},status)


def authorize(client,p,value=True):
    return req(client,"PUT",f"/api/v2/projects/{p['project_id']}/analysis-authorization",{"authorized":value})


def task(p,provider="local"):
    return {"project_id":p["project_id"],"revision":p["revision"],"task":"T1","provider":provider,
            "requirements":"仅合成演示：保存后展示独立金额。"}


def preview(client,body,agent=False):
    return req(client,"POST","/api/v2/analysis"+("/agent" if agent else "")+"/preview",body)


def submit(client,body,pv,agent=False,status=202):
    return req(client,"POST","/api/v2/analysis"+("/agent/jobs" if agent else ""),{**body,"preview_digest":pv["preview_digest"]},status)


def wait(client,job):
    for _ in range(150):
        row=req(client,"GET","/api/v2/analysis/"+job["job_id"])
        if row["status"] not in {"queued","running"}:return row
        time.sleep(.02)
    pytest.fail("analysis did not settle")


def modes(dto):return {row["mode"]:row for row in dto["model_status"]}


def test_profile_read_save_and_offline_guards(client,tmp_path):
    p=create(client);other=create(client,"Other project")
    with patch.dict(os.environ,{**LOCAL,"SHIPREADY_ENABLE_SOL":"1","SHIPREADY_SOL_AGENT_ENABLED":"1"}),          patch.object(la,"request_local") as local,patch.object(la,"request_api") as api,patch.object(sol,"request_sol") as cli,          patch.object(sol,"login_status") as login:
        absent=req(client,"GET",url(p))
        assert absent["channel"]=="OFFLINE" and absent["legacy_compatibility"] and absent["profile_version"]==0
        assert absent["authorization"]["project_authorized"] is False
        assert modes(absent)["LOCAL_QWEN"]["state"]=="CONFIGURED_UNVERIFIED"
        assert modes(absent)["API"]["state"]=="CONFIGURED_UNVERIFIED"
        assert all(v["probe_status"]=="NOT_PERFORMED" and v["reachable"] is None for v in absent["model_status"])
        assert not absent["network_probe_performed"] and not absent["automatic_dispatch"]
        assert LOCAL["SHIPREADY_API_KEY"] not in json.dumps(absent) and "11434" not in json.dumps(absent)
        with closing(sqlite3.connect(tmp_path/"upgrade.sqlite3")) as db:
            assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='v6_model_profiles'").fetchone()
        # Saving a preference isn't approval or a model test.
        saved=save(client,p,"OFFLINE")
        assert saved["profile_version"]==1 and not saved["legacy_compatibility"]
        assert not saved["authorization"]["project_authorized"]
        save(client,p,"SOL","LOCAL_ONLY",version=1,status=422)
        save(client,p,"LOCAL_QWEN",version=0,status=409)
        req(client,"PUT",url(p),{"channel":"OFFLINE","expected_version":1,"api_key":"no"},422)
        authorize(client,p)
        for provider in ("local","api","sol"):
            body={**task(p,provider),"cloud_consent":True}
            pv=preview(client,body);assert pv["status"]=="blocked" and pv["input_bytes"]==0 and pv["model_input"]=={}
            submit(client,body,pv,status=403)
        body={**task(p,"sol_agent"),"cloud_consent":True}
        pv=preview(client,body,agent=True);assert pv["status"]=="blocked" and pv["system_prompt"]==""
        submit(client,body,pv,agent=True,status=403)
        assert req(client,"GET",url(other))["legacy_compatibility"]
        assert save(client,p,"OFFLINE",version=1)["profile_version"]==1 # unchanged preference
        local.assert_not_called();api.assert_not_called();cli.assert_not_called();login.assert_not_called()
        assert client.get(url(p),headers={"Origin":"http://example.invalid"}).status_code==403
        assert client.get(url(p),headers={"X-Forwarded-For":"127.0.0.1"}).status_code==403
        assert client.get("/api/v6/projects/project_"+"0"*32+"/model-profile").status_code==404


def test_configured_api_exact_consent_destination_and_original_opinion(client,tmp_path):
    p=create(client)
    with patch.dict(os.environ,API),patch.object(la,"request_local") as local,patch.object(sol,"request_sol") as cli:
        selected=save(client,p,"API","EXTERNAL_EXPLICIT")
        assert selected["authorization"]["project_authorized"] is False
        body=task(p,"api")
        pv=preview(client,body)
        assert pv["status"]=="authorization_required" and pv["requires_cloud_consent"]
        submit(client,{**body,"cloud_consent":True},pv,status=403)
        authorize(client,p)
        pv=preview(client,body)
        assert pv["status"]=="ready" and pv["cost"]["max_output_tokens"]==512 and pv["cost"]["estimated_amount"] is None
        assert "configured-model.example.invalid" not in json.dumps(pv) and API["SHIPREADY_API_KEY"] not in json.dumps(pv)
        submit(client,body,pv,status=403)
        # Changing the destination invalidates old consent even if requested
        # provider remains the same. No model request has happened yet.
        with patch.dict(os.environ,{"SHIPREADY_API_BASE_URL":"https://different.example.invalid/v1"}):
            submit(client,{**body,"cloud_consent":True},pv,status=409)
        seen=[]
        original=la.request_api
        def mock_http(request):
            seen.append(request)
            wire=json.loads(request.content)
            assert str(request.url)==API["SHIPREADY_API_BASE_URL"]+"/chat/completions"
            assert request.headers["Authorization"]=="Bearer "+API["SHIPREADY_API_KEY"]
            assert wire["model"]==API["SHIPREADY_MODEL"] and wire["max_completion_tokens"]==512
            assert "max_tokens" not in wire and wire["response_format"]["json_schema"]["strict"]
            assert API["SHIPREADY_API_KEY"] not in json.dumps(wire) and not wire["stream"]
            return httpx.Response(200,json={"choices":[{"message":{"content":json.dumps(ANSWER,ensure_ascii=False)},
                                                    "finish_reason":"stop"}],"usage":{"prompt_tokens":200,"completion_tokens":40}})
        async def mocked(settings,task,data,**kwargs):
            return await original(settings,task,data,transport=httpx.MockTransport(mock_http),**kwargs)
        with patch.object(la,"request_api",side_effect=mocked) as actual_mock:
            ended=wait(client,submit(client,{**body,"cloud_consent":True},pv))
            actual_mock.assert_awaited_once()
        assert len(seen)==1 and ended["status"]=="complete",ended
        assert ended["provider"]=="api" and ended["dispatch_receipt"]["provider"]=="API"
        assert ended["dispatch_receipt"]["validation_status"]=="VERIFIED" and ended["calls"]==1
        assert ended["inference_ms"] is None
        assert ended["original_model_opinion"]["advisory_only"] and ended["original_model_opinion"]["observed_fact"] is False
        assert ended["original_model_opinion"]["content"]==ANSWER
        assert "rule_id" in ended["rules"][0] and "rule_id" not in ended["original_model_opinion"]["content"]["rules"][0]
        assert ended["input_tokens"]==200 and ended["output_tokens"]==40
        dto=req(client,"GET",url(p))
        assert modes(dto)["API"]["state"]=="CONFIGURED_UNVERIFIED"
        assert modes(dto)["API"]["activity_state"]=="VALIDATED_RESPONSE_RECORDED"
        assert modes(dto)["API"]["statistics"]["platform_attempts_recorded"]==1
        assert modes(dto)["API"]["statistics"]["external_model_calls"] is None
        assert not dto["network_probe_performed"]
        local.assert_not_called();cli.assert_not_called()
        # Exact original opinion survives a profile change; no new provider call.
        save(client,p,"OFFLINE",version=1)
        history=req(client,"GET","/api/v2/analysis/"+ended["job_id"])
        assert history["original_model_opinion"]==ended["original_model_opinion"]
        assert history["status"]=="complete"
        with closing(sqlite3.connect(tmp_path/"upgrade.sqlite3")) as db:
            rows=db.execute("SELECT * FROM v6_model_profiles WHERE project_id=?",(p["project_id"],)).fetchall()
            payload=json.dumps(rows)
            assert "configured-model.example.invalid" not in payload and API["SHIPREADY_API_KEY"] not in payload
            assert len(rows)==1


def test_local_only_blocks_remote_api_and_qwen_does_not_fallback(client):
    p=create(client)
    authorize(client,p)
    with patch.dict(os.environ,API),patch.object(la,"request_api") as api,patch.object(la,"request_local") as local,patch.object(sol,"request_sol") as cli:
        selected=save(client,p,"API")
        assert not modes(selected)["API"]["policy_permitted"]
        pv=preview(client,{**task(p,"api"),"cloud_consent":True})
        assert pv["status"]=="blocked" and not pv["model_input"]
        submit(client,{**task(p,"api"),"cloud_consent":True},pv,status=403)
        save(client,p,"LOCAL_QWEN",version=1)
        body=task(p)
        pv=preview(client,body)
        assert pv["status"]=="blocked"
        # Explicitly selecting a disabled provider cannot use a different route.
        submit(client,body,pv)
        api.assert_not_called();local.assert_not_called();cli.assert_not_called()


def test_switch_revokes_queued_inline_and_old_preview(client):
    p=create(client);other=create(client,"Unrelated model profile")
    authorize(client,p);authorize(client,other)
    start,release=Event(),Event()
    @asynccontextmanager
    async def delayed():
        start.set();await asyncio.to_thread(release.wait,5);yield
    with patch.dict(os.environ,LOCAL),patch.object(analysis,"model_call_lock",side_effect=delayed),          patch.object(la,"request_local") as local,patch.object(la,"request_api") as api,patch.object(sol,"request_sol") as cli:
        try:
            save(client,p,"LOCAL_QWEN")
            body=task(p);pv=preview(client,body)
            assert pv["status"]=="ready"
            created=submit(client,body,pv)
            assert start.wait(3)
            save(client,p,"OFFLINE",version=1)
            release.set()
            ended=wait(client,created)
            assert ended["status"]=="cancelled" and ended["calls"]==0
            assert "dispatch_requested" not in ended["dispatch_receipt"]["events"]
            save(client,p,"LOCAL_QWEN",version=2)
            # A→B→A must invalidate previously authorized preview.
            submit(client,body,pv,status=409)
            assert req(client,"GET",url(other))["profile_version"]==0
            local.assert_not_called();api.assert_not_called();cli.assert_not_called()
        finally:release.set()


def test_switch_revokes_sol_agent_capability_and_rejects_stale_profile(client):
    p=create(client)
    authorize(client,p)
    with patch.dict(os.environ,{"SHIPREADY_SOL_AGENT_ENABLED":"1"}),patch.object(la,"request_local") as local,          patch.object(la,"request_api") as api,patch.object(sol,"request_sol") as cli:
        save(client,p,"SOL","EXTERNAL_EXPLICIT")
        body={**task(p,"sol_agent"),"cloud_consent":True};pv=preview(client,body,agent=True)
        assert pv["status"]=="ready"
        queued=submit(client,body,pv,agent=True)
        assert queued["status"]=="queued" and queued["claim_capability"]
        save(client,p,"OFFLINE",version=1)
        req(client,"POST",f"/api/v2/analysis/agent/jobs/{queued['job_id']}/claim",
            {"claim_capability":queued["claim_capability"],"worker_label":"synthetic"},409)
        save(client,p,"SOL","EXTERNAL_EXPLICIT",version=2)
        submit(client,body,pv,agent=True,status=409)
        # An explicitly created operator work order remains distinct; no new
        # automatic model execution, even if claimed.
        current=submit(client,body,preview(client,body,agent=True),agent=True)
        claimed=req(client,"POST",f"/api/v2/analysis/agent/jobs/{current['job_id']}/claim",
                    {"claim_capability":current["claim_capability"],"worker_label":"synthetic"})
        assert claimed["platform_model_calls"]==0 and not claimed["agent_execution_confirmed"]
        save(client,p,"OFFLINE",version=3)
        req(client,"POST",f"/api/v2/analysis/agent/jobs/{current['job_id']}/submit",
            {"lease_capability":claimed["lease_capability"],"worker_model":"gpt-6.2-sol","output":ANSWER},409)
        local.assert_not_called();api.assert_not_called();cli.assert_not_called()


@pytest.mark.asyncio
async def test_api_transport_redirect_timeout_invalid_reply_no_retry():
    settings=la.APISettings.configured(API)
    data={"passages":[{"id":"P1","text":"Synthetic bounded input"}]}
    for behavior in ("redirect","timeout","invalid","tool"):
        calls=[]
        def handler(request):
            calls.append(request)
            if behavior=="redirect":return httpx.Response(302,headers={"Location":"https://other.invalid/forbidden"})
            if behavior=="timeout":raise httpx.ReadTimeout("synthetic")
            if behavior=="tool":return httpx.Response(200,json={"choices":[{"finish_reason":"stop","message":{"content":json.dumps(ANSWER),"tool_calls":[{}]}}]})
            return httpx.Response(200,json={"choices":[{"finish_reason":"stop","message":{"content":'{"rules":[],"rules":[],"conflicts":[],"limitations":[]}'}}]})
        with pytest.raises(GatewayError):
            await la.request_api(settings,"T1",data,transport=httpx.MockTransport(handler))
        assert len(calls)==1 and str(calls[0].url)==API["SHIPREADY_API_BASE_URL"]+"/chat/completions"
    with pytest.raises(GatewayError):
        await la.request_api(la.APISettings.configured(API,public_only=True),"T1",data,
                             transport=httpx.MockTransport(lambda _:pytest.fail("public preview attempted network")))


def test_loopback_api_timeout_is_terminal_without_provider_fallback(client):
    p=create(client);authorize(client,p)
    # Existing loopback generic endpoint may be explicitly selected without a
    # cloud network policy. It still needs narrow per-task consent.
    env={**LOCAL,"SHIPREADY_MODEL":"configured-loopback-api"}
    with patch.dict(os.environ,env),patch.object(la,"request_local") as local,patch.object(sol,"request_sol") as cli:
        selected=save(client,p,"API")
        assert modes(selected)["API"]["policy_permitted"]
        body=task(p,"api");pv=preview(client,body)
        assert pv["status"]=="ready" and pv["local_only"]
        submit(client,body,pv,status=403)
        attempts=[]
        original=la.request_api
        def timed_out(request):
            attempts.append(request)
            raise httpx.ReadTimeout("synthetic timeout")
        async def adapter(settings,task,data,**kwargs):
            return await original(settings,task,data,transport=httpx.MockTransport(timed_out),**kwargs)
        with patch.object(la,"request_api",side_effect=adapter) as mocked:
            ended=wait(client,submit(client,{**body,"cloud_consent":True},pv))
            mocked.assert_awaited_once()
        assert ended["status"]=="blocked" and ended["calls"]==1 and ended["original_model_opinion"] is None
        assert len(attempts)==1 and "response_received" not in ended["dispatch_receipt"]["events"]
        assert modes(req(client,"GET",url(p)))["API"]["activity_state"]=="REQUEST_ATTEMPT_RECORDED"
        local.assert_not_called();cli.assert_not_called()


def test_document_reference_keeps_api_wire_empty_and_old_opinion_stays_local(client):
    import base64
    p=create(client);authorize(client,p)
    with patch.dict(os.environ,API),patch.object(la,"request_api") as api,patch.object(la,"request_local") as local,patch.object(sol,"request_sol") as cli:
        save(client,p,"API","EXTERNAL_EXPLICIT")
        marker="PRIVATE_ENTERPRISE_DOCUMENT_V6_SYNTHETIC"
        req(client,"POST",f"/api/v2/knowledge/projects/{p['project_id']}/documents/import",{
            "revision":p["revision"],"files":[{"filename":"policy.txt","content_base64":base64.b64encode(marker.encode()).decode()}]},201)
        dto=req(client,"GET",url(p));assert dto["authorization"]["document_local_only"]
        assert not modes(dto)["API"]["policy_permitted"]
        body={**task(p,"api"),"requirements":marker,"cloud_consent":True}
        pv=preview(client,body)
        assert pv["input_bytes"]==0 and pv["model_input"]=={} and pv["document_local_only"]
        assert marker not in json.dumps(pv)
        ended=submit(client,body,pv)
        assert ended["status"]=="blocked" and ended["calls"]==0
        assert ended["dispatch_receipt"]["provider"]=="OFFLINE"
        api.assert_not_called();local.assert_not_called();cli.assert_not_called()


def test_explicit_agent_accepted_mock_opinion_preserved_without_dispatch(client):
    p=create(client);authorize(client,p)
    with patch.dict(os.environ,{"SHIPREADY_SOL_AGENT_ENABLED":"1"}),patch.object(la,"request_local") as local,          patch.object(la,"request_api") as api,patch.object(sol,"request_sol") as cli:
        save(client,p,"SOL","EXTERNAL_EXPLICIT")
        body={**task(p,"sol_agent"),"cloud_consent":True}
        queued=submit(client,body,preview(client,body,agent=True),agent=True)
        claimed=req(client,"POST",f"/api/v2/analysis/agent/jobs/{queued['job_id']}/claim",{
            "claim_capability":queued["claim_capability"],"worker_label":"mock-v6-qa"})
        ended=req(client,"POST",f"/api/v2/analysis/agent/jobs/{queued['job_id']}/submit",{
            "lease_capability":claimed["lease_capability"],"worker_model":"gpt-6.2-sol","output":ANSWER})
        assert ended["status"]=="complete" and ended["dispatch_receipt"]["validation_status"]=="VERIFIED"
        assert ended["platform_model_calls"]==0 and not ended["agent_execution_confirmed"]
        assert ended["original_model_opinion"]["content"]==ANSWER
        assert "rule_id" in ended["rules"][0] and "rule_id" not in ended["original_model_opinion"]["content"]["rules"][0]
        save(client,p,"OFFLINE",version=1)
        history=req(client,"GET",f"/api/v2/analysis/agent/jobs/{queued['job_id']}")
        assert history["original_model_opinion"]==ended["original_model_opinion"]
        local.assert_not_called();api.assert_not_called();cli.assert_not_called()


def test_missing_verified_source_never_builds_explicit_model_wire():
    # Unit seam: only the route policy, source absence and pre-send budget
    # behavior are exercised. No real run is invented or sent to a provider.
    p={"project_id":"x","revision":"r"}
    for task_name in ("T3","T4"):
        req_=analysis.AnalysisRequest(**p,provider="api",task=task_name,run_id="run",case_id="case")
        data={"source_binding":"verified","source_refs":[],"candidates":[],"diagnosis":[],"observations":[],"evidence":[]}
        with patch.object(analysis,"_build",return_value=(data,"case",[],{**p})),              patch.object(profile,"policy_for_project",return_value=profile.Profile("API","EXTERNAL_EXPLICIT",1,"date")),              patch.object(analysis.private_docs,"blocked",return_value=False),patch.object(analysis,"_settings") as forbidden:
            _,_,omissions,_,settings,_,policy=analysis._prepare(req_)
            assert policy["mode"]==("program_facts" if task_name=="T3" else "program_blocked")
            assert settings is None and omissions
            forbidden.assert_not_called()



def test_default_sol_recommendation_never_overrides_explicit_intent(monkeypatch):
    for key in ("SHIPREADY_MODEL_MODE","SHIPREADY_QWEN_ENABLED","SHIPREADY_API_ENABLED","SHIPREADY_LIVE_ENABLED","SHIPREADY_SOL_DISCOVERY_STATE"):
        monkeypatch.delenv(key,raising=False)
    rows=[{"mode":"CODEX_CLI","state":"CONFIGURED_UNVERIFIED"}]
    auth={"document_local_only":False}
    monkeypatch.setenv("SHIPREADY_SOL_DISCOVERY_STATE","CHATGPT_SIGNED_IN")
    p=profile.Profile()
    result=profile._recommendation(p,auth,rows)
    assert result[:3]==("SOL","EXTERNAL_EXPLICIT","CHATGPT_SIGNED_IN")
    assert p.channel=="OFFLINE" and p.version==0 # recommendation does not save or authorize
    for mode,channel in [("offline","OFFLINE"),("qwen","LOCAL_QWEN"),("api","API")]:
        monkeypatch.setenv("SHIPREADY_MODEL_MODE",mode)
        assert profile._recommendation(p,auth,rows)[0]==channel
    monkeypatch.delenv("SHIPREADY_MODEL_MODE")
    monkeypatch.setenv("SHIPREADY_API_ENABLED","1")
    assert profile._recommendation(p,auth,rows)[0]=="API"
    saved=profile.Profile("LOCAL_QWEN","LOCAL_ONLY",2,"t")
    assert profile._recommendation(saved,auth,rows)[0]=="LOCAL_QWEN"
    assert profile._recommendation(p,{"document_local_only":True},rows)[0]=="OFFLINE"
