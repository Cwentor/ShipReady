"""Public V5 structural impact tests, independent invented projects.

All source imports are inert text. No external service, real data or DB is used.
Each scenario has an unrelated control and explicit approved case versions.
"""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from shipready.source_index import build_source_index
from shipready.source_graph import build_dependency_graph
from shipready.impact import actual_changes, current_change_spans, build_impact

def index(root,rev,files):
    rows=[]
    for name,text in files.items():
        p=root/name;p.parent.mkdir(parents=True,exist_ok=True);raw=text.encode();p.write_bytes(raw)
        rows.append({"path":name,"size":len(raw),"sha256":sha256(raw).hexdigest()})
    return build_source_index(root,{"project_id":"fresh","revision":rev,"source_binding":"unverified","files":rows})

def api_case(cid,method,path,version=7):
    return {"case_id":cid,"case_version":version,"review_state":"approved",
            "steps":[{"step_id":"s","action":"api","method":method,"path":path}],
            "assertions":[{"kind":"api_status","step_id":"s"}]}

def action_case(cid,target,version=4):
    return {"case_id":cid,"case_version":version,"review_state":"approved",
            "steps":[{"step_id":"op","action":"click","target":{"test_id":target}}],
            "assertions":[{"kind":"visible","target":{"test_id":target}}]}

def compare(before,after,cases):
    with TemporaryDirectory() as temp:
        a=index(Path(temp)/"a","a",before);b=index(Path(temp)/"b","b",after)
        diff={"project_id":"fresh","from_revision":"a","to_revision":"b","added":sorted(set(after)-set(before)),
              "changed":sorted(k for k in before.keys()&after.keys() if before[k]!=after[k]),"deleted":sorted(set(before)-set(after))}
        seeds,unknown=actual_changes(b,a,diff);graph=build_dependency_graph(b)
        result=build_impact(b,{},cases,seeds,unknown,kind="actual_revision_diff",candidates=[],graph=graph,
                            change_spans=current_change_spans(b,a,diff))
        for path in result["impact_paths"]:
            assert path["candidate_only"] and not path["runtime_execution_confirmed"]
            assert path["revision"]=="b"
            for step in path["relation"]["steps"]:
                site=step["usage"]
                assert b.source_file_hashes[site["path"]]==site["source_file_sha256"]
                assert b.symbols[site["ref_id"]].snippet_hash==site["snippet_hash"]
        return result,graph

class ParameterImpactV5(unittest.TestCase):
    def assert_exact(self,result,expected):
        self.assertEqual(result["exact_regression_case_versions"],expected, result["impact_paths"])
        for cid,v in expected.items():
            self.assertTrue(any(p["regression_scope"]=="precise_static" and p["regression_case_versions"].get(cid)==v
                                for p in result["impact_paths"]))
        self.assertFalse(any("unrelated" in p["regression_case_versions"] for p in result["impact_paths"]
                             if p["regression_scope"]=="precise_static"))

    def test_configuration_declaration_alias_not_same_name_or_shadow(self):
        before={"settings.py":"LIMIT=4\nOTHER=7\n",
                "decoy.py":"LIMIT=90\n",
                "main.py":"from fastapi import FastAPI\nfrom settings import LIMIT as cap, OTHER\napp=FastAPI()\n@app.get('/quota')\ndef view():return {'cap':cap}\n@app.get('/other')\ndef other():return {'cap':OTHER}\n@app.get('/shadow')\ndef shadow(cap:int=5):return {'cap':cap}\n"}
        after={**before,"settings.py":"LIMIT=6\nOTHER=7\n"}
        result,_=compare(before,after,[api_case("quota","GET","/quota"),api_case("unrelated","GET","/other"),api_case("shadow","GET","/shadow")])
        self.assert_exact(result,{"quota":7})
        self.assertTrue(any(p["changed_object"]["kind"]=="configuration" and p["changed_object"]["name"]=="LIMIT"
                            for p in result["impact_paths"]))
        self.assertTrue(any(d["dimension"]=="database_field" and d["status"]=="unknown" for d in result["unverified_dimensions"]))

    def test_shared_parameter_binding_and_unrelated(self):
        before={"main.py":"from fastapi import FastAPI\nfrom helper import adjust\napp=FastAPI()\n@app.get('/cost')\ndef cost():return {'value':adjust(7)}\n@app.get('/other')\ndef other():return {'value':2}\n",
                "helper.py":"def adjust(units, multiplier=2):\n    return units*multiplier\n"}
        after={**before,"helper.py":"def adjust(units, multiplier=3):\n    return units*multiplier\n"}
        result,_=compare(before,after,[api_case("amount","GET","/cost"),api_case("unrelated","GET","/other")])
        self.assert_exact(result,{"amount":7})
        self.assertTrue(any(b["parameter"]=="units" for p in result["impact_paths"] for e in p["relation"]["steps"] for b in e.get("parameter_bindings",[])))
        self.assertTrue(any(p["changed_object"]["kind"]=="parameter" and p["changed_object"]["name"]=="multiplier" for p in result["impact_paths"]))
        # No values of default arguments are exposed by parameter metadata.
        self.assertNotIn("multiplier=3",str(result["impact_paths"]))

    def test_page_parameter_http_field_state_and_readback(self):
        js="""const control=document.getElementById('purchase');
const chart=document.getElementById('summary');
function send(amount) {
 return fetch('/orders',{method:'POST',body:JSON.stringify({amount:amount})});
}
function submit() {
 const quantity=document.getElementById('units').value;
 return send(quantity);
}
function refresh() {
 return fetch('/summary').then(r=>r.json()).then(data=>{chart.textContent=data.total;});
}
function unrelated(){return fetch('/ping');}
control.addEventListener('click',submit);
document.getElementById('reload').addEventListener('click',refresh);
document.getElementById('unrelated').addEventListener('click',unrelated);
"""
        py="""from fastapi import FastAPI
app=FastAPI()
cache={'total':0,'unused':1}
def write(amount):
    cache['total']=amount+1
@app.post('/orders')
def create(body:dict):
    write(body['amount'])
    return {'ok':True}
@app.get('/summary')
def summary():
    return {'total':cache['total']}
@app.get('/ping')
def ping():return {'unused':cache['unused']}
"""
        before={"front.js":js,"index.html":"<script src='front.js'></script><button id='purchase'></button><input id='units'><p id='summary'></p><button id='reload'></button><button id='unrelated'></button>","main.py":py}
        after={**before,"main.py":py.replace("amount+1","amount+2")}
        cases=[action_case("submit","purchase"),action_case("readback","reload"),
               action_case("unrelated","unrelated"),api_case("post","POST","/orders"),api_case("read","GET","/summary")]
        result,graph=compare(before,after,cases)
        self.assert_exact(result,{"submit":4,"readback":4,"post":7,"read":7})
        self.assertTrue(any(e.get("request_field_bindings") and e["request_field_bindings"][0]["field"]=="amount" for e in graph.http_edges))
        self.assertTrue(any(e["relation"]=="state_field_read_after_write_candidate" for e in graph.semantic_edges))
        self.assertTrue(any(p["behavior"]["target_id"]=="action:click:purchase" and
                            any(e.get("request_field_bindings") for e in p["relation"]["steps"]) for p in result["impact_paths"]))

    def test_js_state_fields_and_unrelated_same_file(self):
        before={"main.js":"""const data={count:1,other:0};
function change() {
 data.count=4;
}
function show() {
 document.getElementById('result').textContent=data.count;
}
function ignored() {
 document.getElementById('other').textContent=data.other;
}
document.getElementById('go').addEventListener('click',change);
document.getElementById('display').addEventListener('click',show);
document.getElementById('skip').addEventListener('click',ignored);
""","index.html":"<script src='main.js'></script><button id='go'></button><button id='display'></button><button id='skip'></button><p id='result'></p><p id='other'></p>"}
        after={**before,"main.js":before["main.js"].replace("data.count=4","data.count=5")}
        result,_=compare(before,after,[action_case("change","go"),action_case("view","display"),action_case("unrelated","skip")])
        self.assert_exact(result,{"change":4,"view":4})
        self.assertTrue(any(p["changed_object"]["kind"]=="state_field" and p["changed_object"]["name"]=="data.count" for p in result["impact_paths"]))

    def test_literal_database_fields_same_connection_only(self):
        before={"main.py":"""import sqlite3
from fastapi import FastAPI
app=FastAPI()
conn=sqlite3.connect(':memory:')
other=sqlite3.connect(':memory:')
@app.post('/store')
def write(n:int):
    conn.execute('UPDATE inventory SET quantity=? WHERE id=?',(n,1))
@app.get('/read')
def read():
    return conn.execute('SELECT quantity FROM inventory').fetchall()
@app.get('/else')
def untouched():
    return other.execute('SELECT quantity FROM inventory').fetchall()
@app.get('/different')
def different():
    return conn.execute('SELECT label FROM inventory').fetchall()
"""}
        after={**before,"main.py":before["main.py"].replace("(n,1)","(n+1,1)")}
        result,graph=compare(before,after,[api_case("store","POST","/store"),api_case("read","GET","/read"),api_case("unrelated","GET","/else"),api_case("different","GET","/different")])
        self.assert_exact(result,{"store":7,"read":7})
        self.assertTrue(any(e["relation"]=="database_field_read_after_write_candidate" and e["object"]["name"]=="inventory.quantity" for e in graph.semantic_edges))
        self.assertTrue(any(p["changed_object"]["kind"]=="database_field" for p in result["impact_paths"]))

    def test_same_line_state_initializers_and_shadowed_helper(self):
        before={"main.js":"""const values={a:1,b:2};
function lookup(id){return document.getElementById(id);}
function alpha(){lookup('alpha').textContent=values.a;}
function beta(){lookup('beta').textContent=values.b;}
lookup('one').addEventListener('click',alpha);
lookup('two').addEventListener('click',beta);
""","index.html":"<script src='main.js'></script><button id='one'></button><button id='two'></button><span id='alpha'></span><span id='beta'></span>"}
        after={**before,"main.js":before["main.js"].replace("a:1","a:3")}
        result,_=compare(before,after,[action_case("alpha","one"),action_case("unrelated","two")])
        self.assert_exact(result,{"alpha":4})
        shadowed={**after,"main.js":after["main.js"]+"\nfunction decoy(lookup){lookup('two').addEventListener('click',alpha);}\n"}
        with TemporaryDirectory() as tmp:
            graph=build_dependency_graph(index(Path(tmp),"a",shadowed))
            self.assertFalse(any(e["from_symbol"]=="decoy" for e in graph.semantic_edges))

    def test_same_line_configuration_and_distinct_writer_fields(self):
        base={"main.py":"""from fastapi import FastAPI
app=FastAPI()
FIRST=1; SECOND=2
state={'a':0,'b':0}
@app.get('/first')
def first():return FIRST
@app.get('/second')
def second():return SECOND
@app.post('/write')
def write():
    state['a']=1; state['b']=2
@app.get('/a')
def read_a():return state['a']
@app.get('/b')
def read_b():return state['b']
"""}
        cases=[api_case("first","GET","/first"),api_case("unrelated","GET","/second"),
               api_case("writer","POST","/write"),api_case("a","GET","/a"),api_case("b","GET","/b")]
        result,_=compare(base,{"main.py":base["main.py"].replace("FIRST=1","FIRST=3")},cases)
        self.assert_exact(result,{"first":7})
        result,_=compare(base,{"main.py":base["main.py"].replace("state['a']=1","state['a']=3")},cases)
        self.assert_exact(result,{"writer":7,"a":7})
        self.assertIn("b",result["expanded_or_ambiguous_case_versions"])

    def test_explicit_vue_setup_static_event_and_response_field(self):
        before={"Panel.vue":"""<template><button data-testid="reveal" @click="load">load</button></template>
<script setup lang="ts">
async function load(){
 const r=await fetch('/quote');
 const data=await r.json();
 document.getElementById('display').textContent=data.cost;
}
</script>""",
                "core.py":"def calculate(n):\n    return n*2\n",
                "main.py":"from fastapi import FastAPI\nfrom core import calculate as calc\napp=FastAPI()\n@app.get('/quote')\ndef view():return {'cost':calc(5)}\n@app.get('/other')\ndef other():return {'cost':9}\n"}
        after={**before,"core.py":"def calculate(n):\n    return n+2\n"}
        result,graph=compare(before,after,[action_case("vue","reveal"),api_case("unrelated","GET","/other")])
        self.assert_exact(result,{"vue":4})
        self.assertTrue(any(e.get("response_field_bindings") for e in graph.http_edges))

import os
from contextlib import contextmanager
from threading import Thread
from unittest.mock import patch
import socket,time

from fastapi import FastAPI
from fastapi.responses import HTMLResponse,Response
from fastapi.testclient import TestClient
import uvicorn
from shipready.api import create_app

def browser_sources(fault):
    html="""<!doctype html><input id="units" data-testid="units" value="7">
<button id="purchase" data-testid="purchase" type="button">Purchase</button>
<button id="help" data-testid="help" type="button">Help</button>
<span id="meter" data-testid="meter">none</span><span id="note" data-testid="note">none</span>
<script src="/front.js"></script>"""
    js="""function lookup(key){return document.getElementById(key);}
const action=lookup('purchase');
const output=lookup('meter');
async function submit(){
 const quantity=Number(lookup('units').value);
 const response=await fetch('/compute',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({amount:quantity})});
 const data=await response.json();
 output.textContent=data.value;
}
function showHelp(){lookup('note').textContent='ready';}
action.addEventListener('click',submit);
lookup('help').addEventListener('click',showHelp);
"""
    backend="""from fastapi import FastAPI
from core import calculate as apply
app=FastAPI()
@app.post('/compute')
def submit(payload:dict):
    return {'value':apply(payload['amount'])}
"""
    calc="def calculate(amount):\n    return amount"+("+2\n" if fault else "*2\n")
    return {"index.html":html,"front.js":js,"main.py":backend,"core.py":calc}

@contextmanager
def browser_target(fault):
    # Trusted fixture application is authored here and instantiated directly;
    # no imported snapshot code is evaluated or executed by the analyzer.
    source=browser_sources(fault);app=FastAPI()
    @app.get("/")
    def home():return HTMLResponse(source["index.html"])
    @app.get("/front.js")
    def script():return Response(source["front.js"],media_type="text/javascript")
    @app.post("/compute")
    def compute(payload:dict):return {"value":payload["amount"]+2 if fault else payload["amount"]*2}
    with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1",0));host=f"http://127.0.0.1:{listener.getsockname()[1]}"
        server=uvicorn.Server(uvicorn.Config(app,access_log=False,log_config=None,lifespan="off"))
        thread=Thread(target=server.run,kwargs={"sockets":[listener]},daemon=True);thread.start()
        try:
            end=time.monotonic()+8
            while thread.is_alive() and not server.started and time.monotonic()<end:time.sleep(.02)
            assert server.started
            yield host
        finally:server.should_exit=True;thread.join(8);assert not thread.is_alive()

@unittest.skipUnless(os.getenv("SHIPREADY_RUNTIME_QA")=="1","Explicit real browser runtime QA")
class BrowserParameterImpactV5(unittest.TestCase):
    def test_real_browser_helper_body_import_alias_and_control(self):
        from qa.runtime.harness import req,case,run,step,text,assert_evidence
        with TemporaryDirectory() as tmp,patch.dict(os.environ,{"SHIPREADY_DATA_DIR":tmp,"SHIPREADY_LIVE_ENABLED":"0",
                     "SHIPREADY_SOL_AGENT_ENABLED":"0"}), TestClient(create_app(data_dir=Path(tmp))) as client:
            parent=None;approved=None
            for fault in (False,True,False):
                with browser_target(fault) as host:
                    body={"name":"Independent public V5 browser parameter","mode":"combined",
                           "files":[{"path":p,"content":v} for p,v in browser_sources(fault).items()],
                           "service":{"base_url":host,"path_prefix":"/","allowed_methods":["GET","POST"],"authorized":True}}
                    if parent:
                        body["parent_revision"]=parent["revision"]
                        project=req(client,"POST",f"/projects/{parent['project_id']}/revisions",body,201)
                    else:
                        project=req(client,"POST","/projects/import",body,201)
                        approved=[case(client,project["project_id"],"Independent purchase result",
                            [step("open"),step("click","purchase"),step("wait_requests",value={"path":"/compute","count":1},timeout_ms=5000),
                             step("observe","meter")],[text("meter","14")],["PUBLIC-V5-BROWSER"],
                             {"synthetic":True,"paths":["/compute"],"dom_values":["14","9"]}),
                            case(client,project["project_id"],"Unrelated help",
                                 [step("open"),step("click","help")],[text("note","ready")],["PUBLIC-V5-CONTROL"])]
                    rr=run(client,project,approved);assert_evidence(client,rr)
                    self.assertEqual({x["case_id"]:x["status"] for x in rr["cases"]},
                                     {approved[0]["case_id"]:"FAIL" if fault else "PASS",approved[1]["case_id"]:"PASS"},rr["observations"])
                    if parent:
                        impact=req(client,"GET",f"/runs/{rr['run_id']}/impact")
                        self.assertEqual(impact["exact_regression_case_versions"],{approved[0]["case_id"]:approved[0]["case_version"]},impact)
                        self.assertEqual(impact["source_binding"],"unverified")
                        self.assertFalse(impact["source_attribution_binding"]["deployed_build_verified"])
                        rows=[p for p in impact["impact_paths"] if p["regression_case_versions"].get(approved[0]["case_id"])]
                        self.assertTrue(any(e.get("request_field_bindings") for p in rows for e in p["relation"]["steps"]),rows)
                        self.assertTrue(any(e.get("response_field_bindings") for p in rows for e in p["relation"]["steps"]),rows)
                        graph=req(client,"GET",f"/projects/{project['project_id']}/revisions/{project['revision']}/source-graph")
                        self.assertTrue(graph["revision_diff"]["impact_paths"])
                        if fault:
                            ranked=req(client,"GET",f"/runs/{rr['run_id']}/source")["source_refs"]
                            self.assertIn(("core.py","calculate"),[(r["path"],r["symbol"]) for r in ranked[:3]],ranked)
                    parent=project
