"""Synthetic metadata/wire negatives; no external model or credential reads."""
from contextlib import closing
import json
import os
import sqlite3
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from shipready import model_document_policy as policy, v2_analysis as api, v2_agent_analysis as agent
from shipready import local_analysis as la, sol

MARKER="PRIVATE_DOCUMENT_FIXTURE_NOT_FOR_MODEL"


def document_metadata(tmp_path,pid):
    # Unit seam: exact role03 metadata table; no original document is fetched.
    with closing(sqlite3.connect(tmp_path/"upgrade.sqlite3")) as db,db:
        db.execute("""CREATE TABLE IF NOT EXISTS v2_knowledge_documents(project_id TEXT NOT NULL,
            document_id TEXT,version INTEGER,revision TEXT,filename TEXT,content_sha256 TEXT,
            original BLOB,metadata TEXT,created_at TEXT)""")
        db.execute("INSERT INTO v2_knowledge_documents VALUES(?,?,?,?,?,?,?,?,?)",
            (pid,"doc_fixture",1,"rev1",MARKER+".txt","b"*64,MARKER.encode(),"{}","2026-12-27"))


def test_document_policy_holds_otherwise_authorized_dispatch_and_claim(tmp_path,monkeypatch):
    monkeypatch.setenv("SHIPREADY_DATA_DIR",str(tmp_path))
    monkeypatch.setenv("SHIPREADY_SOL_AGENT_ENABLED","1")
    app=FastAPI()
    app.include_router(api.router,prefix="/api/v2")
    with patch.object(api,"_project",side_effect=lambda p,r=None:{"project_id":p,"revision":r or "rev1","content_digest":"same"}),          patch.object(la,"request_local") as local,patch.object(sol,"request_sol") as cli,patch.object(sol,"enabled",return_value=True),          TestClient(app,base_url="http://127.0.0.1",client=("127.0.0.1",40000)) as c:
        def req(method,path,payload=None,status=200):
            res=c.request(method,"/api/v2"+path,**({"json":payload} if payload is not None else {}))
            assert res.status_code==status,(path,res.text[:1200])
            return res.json()
        body={"project_id":"p1","revision":"rev1","task":"T1","requirements":MARKER,"provider":"sol_agent","cloud_consent":True}
        req("PUT","/projects/p1/analysis-authorization",{"authorized":True})
        old=req("POST","/analysis/agent/preview",body)
        assert old["status"]=="ready" and MARKER in json.dumps(old["model_input"])
        queued=req("POST","/analysis/agent/jobs",{**body,"preview_digest":old["preview_digest"]},202)
        assert queued["status"]=="queued"
        document_metadata(tmp_path,"other-project")
        assert not policy.blocked("p1"),"another project's documents do not taint this project"
        document_metadata(tmp_path,"p1")
        assert policy.blocked("p1")
        req("POST",f"/analysis/agent/jobs/{queued['job_id']}/claim",{"claim_capability":queued["claim_capability"],
            "worker_label":"synthetic"},409)
        for provider in ("local","sol"):
            inline={**body,"provider":provider}
            preview=req("POST","/analysis/preview",inline)
            assert preview["status"]=="blocked" and preview["input_bytes"]==0
            assert preview["model_input"]=={} and preview["input"]=={} and MARKER not in json.dumps(preview)
            assert preview["document_local_only"] is True
            job=req("POST","/analysis",{**inline,"preview_digest":preview["preview_digest"]},202)
            assert job["status"]=="blocked" and job["calls"]==0 and not job["suggestions"]
            assert job["dispatch_receipt"]["provider"]=="OFFLINE"
        for provider in ("local","sol","sol_agent"):
            t2={k:v for k,v in body.items() if k!="requirements"}
            t2.update(task="T2",provider=provider,
                rules=[{"rule_id":"R1","action":MARKER,"expected":MARKER,"passage_ids":["P1"]}],
                targets=[{"target_id":"T1","test_id":"fixture"}])
            preview_t2=req("POST","/analysis/agent/preview" if provider=="sol_agent" else "/analysis/preview",t2)
            assert preview_t2["status"]=="blocked" and preview_t2["model_input"]=={} and MARKER not in json.dumps(preview_t2)
        preview=req("POST","/analysis/agent/preview",body)
        assert preview["status"]=="blocked" and preview["input_bytes"]==0
        assert preview["model_input"]=={} and preview["response_schema"]=={} and preview["system_prompt"]==""
        assert MARKER not in json.dumps(preview)
        offline=req("POST","/analysis/agent/jobs",{**body,"preview_digest":preview["preview_digest"]},202)
        assert offline["status"]=="blocked" and "claim_capability" not in offline
        assert offline["dispatch_receipt"]["provider"]=="OFFLINE"
        local.assert_not_called();cli.assert_not_called()
        # A model guard does not globally affect no-document project modes.
        body={**body,"project_id":"p2"}
        req("PUT","/projects/p2/analysis-authorization",{"authorized":True})
        assert req("POST","/analysis/agent/preview",body)["status"]=="ready"


def test_document_reference_blocks_even_without_document_row(tmp_path,monkeypatch):
    monkeypatch.setenv("SHIPREADY_DATA_DIR",str(tmp_path))
    with closing(sqlite3.connect(tmp_path/"upgrade.sqlite3")) as db,db:
        db.execute("CREATE TABLE v2_knowledge_requirements(project_id TEXT, definition TEXT)")
        db.execute("INSERT INTO v2_knowledge_requirements VALUES(?,?)",("linked",
            json.dumps({"source":{"document_ref":{"document_id":"doc","version":1},"text":MARKER}})))
        db.execute("INSERT INTO v2_knowledge_requirements VALUES(?,?)",("unlinked",json.dumps({"source":{"text":"other"}})))
        db.execute("INSERT INTO v2_knowledge_requirements VALUES(?,?)",("broken","bad metadata"))
    assert policy.blocked("linked") and policy.blocked("broken")
    assert not policy.blocked("unlinked") and not policy.blocked("absent")


def test_queued_old_inline_t1_rechecked_after_document_import(tmp_path,monkeypatch):
    import asyncio
    import time
    from contextlib import asynccontextmanager
    from threading import Event
    monkeypatch.setenv("SHIPREADY_DATA_DIR",str(tmp_path))
    start,release=Event(),Event()
    @asynccontextmanager
    async def delayed_lock():
        start.set()
        await asyncio.to_thread(release.wait,5)
        yield
    env={"SHIPREADY_LIVE_ENABLED":"1","SHIPREADY_API_BASE_URL":"http://127.0.0.1:11434/v1",
         "SHIPREADY_MODEL_ALLOW_LOOPBACK_HTTP":"1","SHIPREADY_MODEL":la.MODEL,
         "SHIPREADY_MODEL_MAX_TOKENS":"896","SHIPREADY_MODEL_API_KEY":"synthetic-only-test",
         "SHIPREADY_API_KEY":"synthetic-only-test","SHIPREADY_MODEL_TIMEOUT_S":"2","SHIPREADY_MODEL_TOKEN_FIELD":"max_tokens"}
    app=FastAPI();app.include_router(api.router,prefix="/api/v2")
    with patch.dict(os.environ,env),patch.object(api,"_project",side_effect=lambda p,r=None:
        {"project_id":p,"revision":r or "rev1","content_digest":"same"}),patch.object(api,"model_call_lock",side_effect=delayed_lock),         patch.object(la,"request_local") as forbidden,TestClient(app,base_url="http://127.0.0.1") as client:
        try:
            auth=client.put("/api/v2/projects/p1/analysis-authorization",json={"authorized":True})
            assert auth.status_code==200
            body={"project_id":"p1","revision":"rev1","task":"T1","requirements":MARKER}
            preview=client.post("/api/v2/analysis/preview",json=body).json()
            assert preview["status"]=="ready",preview
            submitted=client.post("/api/v2/analysis",json={**body,"preview_digest":preview["preview_digest"]})
            assert submitted.status_code==202,submitted.text
            assert start.wait(3),"queued task reached mock dispatch gate"
            document_metadata(tmp_path,"p1")
            release.set()
            for _ in range(100):
                result=client.get("/api/v2/analysis/"+submitted.json()["job_id"]).json()
                if result["status"] not in {"queued","running"}:break
                time.sleep(.03)
            assert result["status"]=="blocked" and result["calls"]==0,result
            assert "dispatch_requested" not in result["dispatch_receipt"]["events"]
            forbidden.assert_not_called()
        finally:
            release.set()
