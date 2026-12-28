"""Role04 public synthetic controls. No owner account/project or model calls."""
from __future__ import annotations

from contextlib import closing, contextmanager
from hashlib import sha256
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import json,os,sqlite3,threading,time
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from qa.runtime.harness import MODELS_OFF,req,case,step,text
from qa.runtime_observation_lab import Lab,running_lab
from shipready.api import create_app
from shipready.independent_readback import OrdinaryReadbackSession,OrdinaryRecord,OrdinarySnapshot,new_snapshot_id
from shipready.operation_oracle import OrdinaryJourneyClientRegistry,evaluate_ordinary_create
from shipready.runtime_events import build_problem_facts
from shipready.oracle_manifest import digest
from shipready.v2_common import request_scope

def scope():
    return {"project_id":"project_fixture","revision":"revision_fixture","run_id":"run_"+uuid4().hex,
            "case_id":"case_fixture","case_version":1,"rule_digest":digest("approved fixture rule"),
            "plan_digest":digest("controller fixed plan"),"target_build":digest("synthetic build fixture")}

def test_actual_api_problem_projection_and_bad_evidence(tmp_path,monkeypatch):
    from test_v2_scenarios import target,inventory,http_oracle,queue,terminal,service
    from test_oracle_ledger_next import make_rule,review,generated
    for k,v in MODELS_OFF.items():monkeypatch.setenv(k,v)
    with TestClient(create_app(data_dir=tmp_path)) as api, service() as (registered,seen):
        p=target(api,mode="service",service=registered)
        inventory(api,p)
        oracle=http_oracle()
        oracle["plans"][0]["vectors"][0]["expected"]["slots"]=4
        requirement=make_rule(api,p,oracle);review(api,p,requirement)
        approved=generated(api,p,True)
        r=terminal(api,queue(api,p,[approved],isolate=True))
        with request_scope(tmp_path):
            facts=build_problem_facts(r["run_id"])
        problem,=[p for p in facts["problems"] if p["kind"]=="ASSERTION_MISMATCH"]
        assert problem["status"]=="FAIL" and problem["verification_status"]=="VERIFIED_FAILURE",facts
        assert (problem["expected"],problem["actual"],problem["difference"],problem["status_code"])==(4,3,-1,200)
        assert problem["project_id"]==p["project_id"] and problem["case_id"]==approved["case_id"]
        assert problem["steps"] and problem["trace_evidence_ids"] and problem["rule_refs"]
        assert problem["independent_readback"] is False
        assert all(ref["evidence_digest"] for ref in problem["evidence_refs"])
        note=next(e for e in r["evidence"] if e["assertion_id"]==problem["assertion_id"] and e["kind"]=="api_observation")
        file=tmp_path/"v2-evidence"/r["run_id"]/note["filename"]
        original=file.read_bytes();file.write_bytes(b"changed")
        with request_scope(tmp_path):damaged=build_problem_facts(r["run_id"])
        assert not any(p["status"]=="FAIL" for p in damaged["problems"])
        file.write_bytes(original)
        # A different run may not supply this observation.
        r2=terminal(api,queue(api,p,[approved],isolate=True))
        with request_scope(tmp_path):other=build_problem_facts(r2["run_id"])
        assert {p["problem_id"] for p in other["problems"]}.isdisjoint({p["problem_id"] for p in facts["problems"]})
        assert seen==["/api/slots/sample-1"]*2

def test_no_document_actual_http_error_not_business_fail(tmp_path,monkeypatch):
    for k,v in MODELS_OFF.items():monkeypatch.setenv(k,v)
    with TestClient(create_app(data_dir=tmp_path)) as api:
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*_):pass
            def do_GET(self):
                self.send_response(503);self.send_header("Content-Length","0");self.end_headers()
        server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
        t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
        try:
            p=req(api,"POST","/projects/import",{"name":"synthetic no documents","mode":"service","service":{
                "base_url":f"http://127.0.0.1:{server.server_port}","path_prefix":"/api","allowed_methods":["GET"],"authorized":True}},201)
            c=case(api,p["project_id"],"Declared provisional response",[{"action":"api","method":"GET","path":"/api/check"}],
                [{"kind":"api_status","expected":200}],["Operator provisional exploration; no document"] )
            r=req(api,"POST","/runs",{"project_id":p["project_id"],"revision":p["revision"],"case_ids":[c["case_id"]]},202)
            from test_v2_scenarios import terminal
            r=terminal(api,r)
            with request_scope(tmp_path):facts=build_problem_facts(r["run_id"])
            assert facts["problems"] and all(x["status"]=="UNKNOWN" for x in facts["problems"]),facts
            assert any(x.get("status_code")==503 and x["verification_status"]=="VERIFIED_OBSERVATION" for x in facts["problems"])
            assert not any(x["independent_readback"] for x in facts["problems"])
        finally:server.shutdown();server.server_close();t.join(5)


CREATE_HTML="""<!doctype html><meta charset="utf-8">
<button type="button" data-testid="login">Login fixture actor</button>
<button type="button" data-testid="create">Create one</button>
<button type="button" data-testid="detail">View detail</button>
<output data-testid="device">device-1</output><output data-testid="case">case-1</output>
<output data-testid="id">waiting</output><output data-testid="login-state">guest</output>
<script>
const by=id=>document.querySelector('[data-testid='+id+']');
by('login').onclick=()=>{sessionStorage.setItem('fixture-role','creator');by('login-state').textContent='creator';};
const update=async(path,method='GET')=>{
 const r=await fetch(path,{method}); const x=await r.json();by('id').textContent=x.id===null?'none':String(x.id);
};
by('create').onclick=()=>{if(sessionStorage.getItem('fixture-role')==='creator')update('/create','POST');};
by('detail').onclick=()=>{if(sessionStorage.getItem('fixture-role')==='creator')update('/detail');};
if(sessionStorage.getItem('fixture-role')==='creator'){by('login-state').textContent='creator';update('/detail');}
</script>"""

@contextmanager
def create_lab(path,variant):
    with closing(sqlite3.connect(path)) as db:
        db.execute("create table tasks(id integer primary key, creator text, device text, testcase text)")
        db.commit()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*_):pass
        def reply(self,body,ctype):
            raw=body.encode();self.send_response(200);self.send_header("Content-Type",ctype)
            self.send_header("Content-Length",str(len(raw)));self.end_headers();self.wfile.write(raw)
        def do_GET(self):
            if self.path=="/":return self.reply(CREATE_HTML,"text/html")
            with closing(sqlite3.connect(path)) as db:
                row=db.execute("select id from tasks order by id desc limit 1").fetchone()
            self.reply(json.dumps({"id":row[0] if row else None}),"application/json")
        def do_POST(self):
            if variant!="B":
                with closing(sqlite3.connect(path)) as db:
                    db.execute("insert into tasks(creator,device,testcase) values ('actor-1','device-1','case-1')")
                    db.commit()
            self.reply('{"id":1}',"application/json")
    server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:yield f"http://127.0.0.1:{server.server_port}"
    finally:server.shutdown();server.server_close();thread.join(5)

@pytest.mark.skipif(not os.getenv("SHIPREADY_CHROMIUM_EXECUTABLE"),reason="Explicit sandboxed Chromium required")
@pytest.mark.parametrize("variant,want",[("A","PASS"),("B","FAIL"),("C","PASS")])
def test_actual_ordinary_single_create_readback(tmp_path,variant,want):
    """Actual sandbox browser, HTTP write and read-only SQLite transactions.
    Fixture login is client-only, not real authentication/permission proof.
    """
    from playwright.sync_api import sync_playwright,expect
    origin="https://ordinary-fixture.shipready.invalid"
    path=tmp_path/"isolated.sqlite";store=digest("approved-isolated-store:"+str(path))
    frozen=scope();reader_calls=[]
    def read():
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)) as db:
            db.execute("BEGIN")
            rows=db.execute("select id,creator,device,testcase from tasks order by id").fetchall()
            sid=new_snapshot_id()
            db.commit()
        reader_calls.append(sid)
        return OrdinarySnapshot(sid,store,tuple(OrdinaryRecord(*(digest(str(v)) for v in r)) for r in rows))
    private=tmp_path/"private";private.mkdir(mode=0o700)
    readback=OrdinaryReadbackSession(private,scope=frozen,store_digest=store,reader_ref="sqlite-readonly",
        reader=read,authorized=True,deadline_ns=time.monotonic_ns()+40_000_000_000,allowed_delay_ms=0)
    expected={"creator_digest":digest("actor-1"),"device_digest":digest("device-1"),"case_digest":digest("case-1")}
    contract={"comparator_id":"shipready.ordinary_create","comparator_version":1,"source_kind":"business_invariant",
              "allowed_delay_ms":0,"ordinary_create":{"intent":"create_one","role_ref":"creator","expected_delta":1,
              "require_creator_device_case_match":True,"require_detail_refresh_match":True}}
    with create_lab(path,variant) as host,httpx.Client(trust_env=False,follow_redirects=False,timeout=3) as http,sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=os.environ["SHIPREADY_CHROMIUM_EXECUTABLE"],
                                  chromium_sandbox=True,args=["--disable-dev-shm-usage"])
        observed={};unexpected=[];contexts=[]
        def make_page():
            context=browser.new_context(offline=True,service_workers="block")
            contexts.append(context)
            def forward(route):
                request=route.request;u=urlsplit(request.url)
                if not (u.scheme=="https" and u.netloc=="ordinary-fixture.shipready.invalid" and not u.query
                       and (request.method,u.path) in {("GET","/"),("POST","/create"),("GET","/detail")}):
                    unexpected.append(request.method);route.abort();return
                response=http.request(request.method,host+u.path)
                observed[request]=("rq_"+uuid4().hex,response.status_code,sha256(response.content).hexdigest(),u.path)
                route.fulfill(status=response.status_code,body=response.content,content_type=response.headers["Content-Type"],
                    headers={"Content-Security-Policy":"default-src 'none'; script-src 'unsafe-inline'; connect-src 'self'; form-action 'none'; sandbox allow-scripts allow-same-origin",
                             "Cache-Control":"no-store"})
            context.route("**/*",forward)
            context.route_web_socket("**/*",lambda socket:socket.close(code=1008,reason="fixture"))
            p=context.new_page();assert p.goto(origin+"/").status==200
            p.get_by_test_id("login").click();expect(p.get_by_test_id("login-state")).to_have_text("creator")
            return p,"pg_"+uuid4().hex,"ctx_"+uuid4().hex
        page,pg,ctx=make_page()
        def observe(phase):
            nonlocal page,pg,ctx
            if phase=="relogin":
                page,pg,ctx=make_page()
            endpoint="/create" if phase=="ordinary_create" else "/detail"
            prior=set(observed)
            with page.expect_response(lambda r:r.url==origin+endpoint) as response:
                if phase=="refresh":page.reload(wait_until="domcontentloaded")
                else:page.get_by_test_id("create" if phase=="ordinary_create" else "detail").click()
            reply=response.value;rid,status,checksum,_path=observed[reply.request]
            assert reply.status==status and sha256(reply.body()).hexdigest()==checksum
            actual=reply.json()["id"];show="none" if actual is None else str(actual)
            expect(page.get_by_test_id("id")).to_have_text(show)
            request_count=sum(observed[r][3]==endpoint for r in set(observed)-prior)
            assert request_count==1
            return {"role_ref":"creator","page_id":pg,"context_id":ctx,"operation_id":"op_"+uuid4().hex,
                    "request_id":rid,"gesture_kind":"RELOAD" if phase=="refresh" else "JS_CLICK",
                    "request_count":request_count,"status_code":status,"logical_id_digest":digest(page.get_by_test_id("id").inner_text()),
                    "selected_device_digest":digest(page.get_by_test_id("device").inner_text()),
                    "selected_case_digest":digest(page.get_by_test_id("case").inner_text())}
        client_dir=tmp_path/"client";client_dir.mkdir(mode=0o700)
        registry=OrdinaryJourneyClientRegistry(client_dir,scope=frozen,role_ref="creator",authorized=True,observer=observe,contract=contract,expected_identity=expected)
        reads={"before":readback.capture("before")};clients={}
        try:
            clients["ordinary_create"]=registry.capture("ordinary_create")
            readback.note_create_response(clients["ordinary_create"])
            reads["after"]=readback.capture("after",causal_ref=clients["ordinary_create"])
            clients["detail"]=registry.capture("detail")
            clients["refresh"]=registry.capture("refresh")
            reads["refreshed"]=readback.capture("refreshed",causal_ref=clients["refresh"])
            clients["relogin"]=registry.capture("relogin")
            reads["relogin"]=readback.capture("relogin",causal_ref=clients["relogin"])
            result=evaluate_ordinary_create(contract,frozen,client_registry=registry,readback_session=readback,
                    client_refs=clients,read_refs=reads,expected_identity=expected)
            assert result["status"]==want,result
            assert result["mode"]=="SYNTHETIC" and result["owner_live_verified"] is False
            assert result["independent_readback"] is True and len(reader_calls)==4 and len(set(reader_calls))==4
            assert not unexpected
            if variant=="B":assert result["reason_code"]=="ORDINARY_SINGLE_CREATE_DELTA_VIOLATED"
            def replay(refs):
                return evaluate_ordinary_create(contract,frozen,client_registry=registry,readback_session=readback,
                    client_refs=clients,read_refs=refs,expected_identity=expected)
            assert replay({**reads,"relogin":reads["after"]})["status"]=="UNKNOWN"
            assert evaluate_ordinary_create(contract,{**frozen,"revision":"wrong"},client_registry=registry,
                readback_session=readback,client_refs=clients,read_refs=reads,expected_identity=expected)["status"]=="UNKNOWN"
            assert evaluate_ordinary_create(contract,frozen,client_registry=registry,readback_session=readback,
                client_refs=clients,read_refs=reads,expected_identity={**expected,"creator_digest":digest("changed")})["status"]=="BLOCKED"
            file=private/(reads["after"]["evidence_id"]+".json");raw=file.read_bytes()
            file.write_bytes(raw+b" ")
            assert replay(reads)["status"]=="UNKNOWN"
            file.write_bytes(raw)
            assert replay(reads)["status"]==want
        finally:
            for c in contexts:c.close()
            browser.close()


@pytest.mark.skipif(not os.getenv("SHIPREADY_CHROMIUM_EXECUTABLE"),reason="Explicit sandboxed Chromium required")
@pytest.mark.parametrize("variant,order,want",[("A","old_first","PASS"),("A","new_first","PASS"),("B","new_first","FAIL"),("C","new_first","PASS")])
def test_actual_race_response_object_and_dom_problem(tmp_path,monkeypatch,variant,order,want):
    """Real sandboxed product runner, actual loopback requests, readonly
    independent backing-store comparison. No documented business rule:
    mismatch is an observed anomaly, not a signed business FAIL.
    """
    from urllib.parse import parse_qs
    from test_v2_scenarios import terminal
    for k,v in MODELS_OFF.items():monkeypatch.setenv(k,v)
    store=tmp_path/"metric.sqlite"
    with closing(sqlite3.connect(store)) as conn:
        conn.execute("create table metric(selection text primary key, entity text not null)")
        conn.executemany("insert into metric values (?,?)",[("A","A"),("B","B")]);conn.commit()
    # Same backing store used by metric service; independent test reads
    # through a separate read-only connection, not the service endpoint.
    def independent_metric():
        with closing(sqlite3.connect(store.resolve().as_uri()+"?mode=ro",uri=True)) as db:
            db.execute("BEGIN")
            rows=dict(db.execute("select selection,entity from metric order by selection").fetchall())
            db.commit()
            return rows
    reference=independent_metric()
    class BackedLab(Lab):
        def handler(self):
            Parent=super().handler()
            class Handler(Parent):
                def reply(self,data,status=200,mime="application/json"):
                    path=urlsplit(self.path)
                    if path.path=="/metric" and status==200:
                        key=parse_qs(path.query)["entity"][0]
                        with closing(sqlite3.connect(store)) as db:
                            row=db.execute("select entity from metric where selection=?",(key,)).fetchone()
                        data={"entity":row[0]}
                    return super().reply(data,status,mime)
            return Handler
    lab=BackedLab(tmp_path/"unused.sqlite",variant=variant)
    data=tmp_path/"run"
    with running_lab(lab) as host,TestClient(create_app(data_dir=data)) as api:
        p=req(api,"POST","/projects/import",{"name":"Synthetic backed race","mode":"service","service":{
            "base_url":host,"path_prefix":"/","allowed_methods":["GET"],"authorized":True}},201)
        c=case(api,p["project_id"],"Current object and visible reading",
            [step("open"),step("click","choose-a"),step("wait","ready",value="ready-A",timeout_ms=5000),
             step("click","choose-b"),step("wait","settled",value="stable",timeout_ms=5000)],
            [text("selected","B"),text("reading",reference["B"])],["Independent synthetic metric reference, no imported document"],
            {"synthetic":True,"paths":["/metric","/ack","/barrier"],"query_values":{"entity":["A","B"],"outcome":["completed"]},
             "response_values":{"entity":["A","B"]},"dom_values":["A","B","stable"]})
        run=req(api,"POST","/runs",{"project_id":p["project_id"],"revision":p["revision"],"case_ids":[c["case_id"]]},202)
        try:
            assert lab.arrived["A"].wait(6) and lab.arrived["B"].wait(6)
            assert lab.request_order==["A","B"]
            first,second=("A","B") if order=="old_first" else ("B","A")
            lab.released[first].set();assert lab.acked[first].wait(6)
            lab.released[second].set();assert lab.acked[second].wait(6)
            record=terminal(api,run)
            assert record["functional_status"]==want,record
            assert independent_metric()==reference
        finally:lab.release_all()
        with request_scope(data):facts=build_problem_facts(record["run_id"])
        candidates=[r for r in facts["problems"] if r["kind"]=="ASSERTION_MISMATCH"]
        if want=="PASS":
            assert not candidates,facts
        else:
            anomaly,=candidates
            assert anomaly["status"]=="UNKNOWN" and anomaly["verification_status"]=="VERIFIED_OBSERVATION"
            assert (anomaly["expected"],anomaly["actual"])==("B","A")
            assert anomaly["screenshot_evidence_ids"] and anomaly["trace_evidence_ids"]
            context=anomaly["observed_facts"]
            response=[r for r in context if r.get("kind")=="request_response" and r.get("path")=="/metric"]
            if not any(r.get("response_fields") for r in response):
                response=[r for r in context if r.get("kind")=="upstream_response" and r.get("path")=="/metric"]
            assert [r["response_fields"]["entity"] for r in response if r.get("response_fields")]==["B","A"],context
            assert any(r.get("kind")=="dom_read" and r.get("value")=="B" for r in context)
            assert any(r.get("kind")=="dom_read" and r.get("value")=="A" for r in context)
            assert not anomaly["independent_readback"] # external SQL reference is test harness, not product receipt


def test_ordinary_missing_wrong_store_and_cached_snapshot_rejected(tmp_path):
    frozen=scope();store=digest("authorized isolated fixture")
    deadline=time.monotonic_ns()+5_000_000_000
    cached=OrdinarySnapshot(new_snapshot_id(),store,())
    for name,reader in [
        ("wrong_store",lambda:OrdinarySnapshot(new_snapshot_id(),digest("other store"),())),
        ("cached",lambda:cached),
        ("service_self_report",lambda:{"record_count":0,"independently_verified":True}),
    ]:
        directory=tmp_path/name;directory.mkdir(mode=0o700)
        session=OrdinaryReadbackSession(directory,scope=frozen,store_digest=store,reader_ref="fixture",
            reader=reader,authorized=True,deadline_ns=deadline,allowed_delay_ms=0)
        assert session.capture("before") is None
        with pytest.raises(ValueError):session.capture("before")
    directory=tmp_path/"unauthorized";directory.mkdir(mode=0o700)
    with pytest.raises(ValueError):
        OrdinaryReadbackSession(directory,scope=frozen,store_digest=store,reader_ref="fixture",
            reader=lambda:cached,authorized=False,deadline_ns=deadline,allowed_delay_ms=0)
    session=OrdinaryReadbackSession(directory,scope=frozen,store_digest=store,reader_ref="fixture",
            reader=lambda:OrdinarySnapshot(new_snapshot_id(),store,()),authorized=True,deadline_ns=deadline,allowed_delay_ms=0)
    baseline=session.capture("before")
    assert session.verify(baseline,scope=frozen,stage="before")
    assert session.verify(baseline,scope={**frozen,"run_id":"another-run"},stage="before") is None
    with pytest.raises(FileExistsError):
        OrdinaryReadbackSession(directory,scope=frozen,store_digest=store,reader_ref="fixture",
            reader=lambda:cached,authorized=True,deadline_ns=deadline,allowed_delay_ms=0)
