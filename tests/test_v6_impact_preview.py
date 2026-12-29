"""Independent public fixtures for read-only planned impact analysis."""
from pathlib import Path
from tempfile import TemporaryDirectory
from hashlib import sha256
import unittest
from fastapi import HTTPException

from shipready.source_index import build_source_index, digest
from shipready.v6_impact_preview import preview_index, preview_impact

FILES={
 "settings.ts":"export const waitTime = 3000;\nexport const unrelated = 100;\nexport const state = {count:0,tag:1};\n",
 "Panel.vue":"""<template><button data-testid="try" @click="run">Try</button><button data-testid="other" @click="unrelatedAction">Other</button><button data-testid="count" @click="count">Count</button><button data-testid="tag" @click="tag">Tag</button></template>
<script setup lang="ts">
import {waitTime,unrelated,state} from './settings';
function run(){ window.setTimeout(()=>{},waitTime); }
function unrelatedAction(){ return unrelated; }
function count(){ return state.count; }
function tag(){ return state.tag; }
</script>""",
 "api.py":"""from fastapi import FastAPI
app = FastAPI()
def transform(amount: int = 3):
    return amount * 2
@app.get('/public/first')
def first():
    return transform()
@app.get('/public/other')
def second():
    return 1
""",
}
def case(id,target):
    return {"project_id":"public","case_id":id,"case_version":7,"review_state":"approved",
            "steps":[{"action":"click","target":{"test_id":target}}],"assertions":[]}
def api_case(id,path):
    return {"project_id":"public","case_id":id,"case_version":2,"review_state":"approved",
            "steps":[{"step_id":"call","action":"api","method":"GET","path":path}],"assertions":[]}
CASES=[case("try-case","try"),case("other-case","other"),case("count-case","count"),case("tag-case","tag"),
       api_case("first-case","/public/first"),api_case("other-api","/public/other")]

class Preview(unittest.TestCase):
    def setUp(self):
        self.folder=TemporaryDirectory();self.addCleanup(self.folder.cleanup)
        self.root=Path(self.folder.name)
        rows=[]
        for name,s in FILES.items():
            p=self.root/name;p.write_text(s)
            rows.append({"path":name,"size":p.stat().st_size,"sha256":sha256(p.read_bytes()).hexdigest()})
        self.manifest={"project_id":"public","revision":"rev-public","content_digest":"exact-public",
                       "source_binding":"unverified","files":rows}
        self.index=build_source_index(self.root,self.manifest)
    def body(self,path,line,after,ref_id=None):
        before=FILES[path].splitlines()[line-1]
        return {"path":path,"start_line":line,"end_line":line,"before":before,"after":after,
                "snippet_hash":digest(before),**({"ref_id":ref_id} if ref_id else {})}
    def preview(self,b):
        before={p:p.read_bytes() for p in self.root.iterdir()}
        r=preview_index(self.index,self.manifest,b,cases=CASES)
        self.assertEqual(before,{p:p.read_bytes() for p in self.root.iterdir()})
        self.assertFalse(r["target_execution"]);self.assertFalse(r["auto_apply"]);self.assertEqual(r["model_calls"],0)
        self.assertEqual(r["source"]["snippet_hash"],b["snippet_hash"])
        for p in r["impact_paths"]:
            self.assertTrue(p["candidate_only"]);self.assertFalse(p["runtime_execution_confirmed"])
            self.assertEqual(p["project_id"],"public");self.assertEqual(p["revision"],"rev-public")
        return r
    def related(self,r):
        return {k for p in r["impact_paths"] for k in p["regression_case_versions"]}
    def test_configuration_exact_read_and_negative_control(self):
        r=self.preview(self.body("settings.ts",1,"export const waitTime = 10000;"))
        self.assertTrue(r["coverage"]["after_syntax_symbol_paired"],r)
        self.assertEqual(self.related(r),{"try-case"},r)
        self.assertEqual(r["related_case_versions"],{"try-case":7})
        self.assertNotIn("other-case",r["related_case_versions"])
        self.assertTrue(any(p["changed_object"]["name"]=="waitTime" for p in r["impact_paths"]))
        self.assertEqual([d["kind"] for d in r["change"]["diff"]],["remove","add"])
        self.assertEqual(r["change"]["diff"][0]["old_line"],1)
    def test_state_field_scope_discriminates_unrelated_reader(self):
        r=self.preview(self.body("settings.ts",3,"export const state = {count:4,tag:1};"))
        self.assertEqual(self.related(r),{"count-case"},r)
        self.assertTrue(any(p["changed_object"]["name"]=="state.count" for p in r["impact_paths"]),r)
    def test_parameter_scope_and_other_route_control(self):
        r=self.preview(self.body("api.py",3,"def transform(amount: int = 4):"))
        self.assertIn("first-case",self.related(r))
        self.assertNotIn("other-api",self.related(r))
        self.assertTrue(any(p["changed_object"]["kind"]=="parameter" for p in r["impact_paths"]),r)
    def test_mismatched_digest_path_ref_range_and_old_text_refused(self):
        b=self.body("settings.ts",1,"export const waitTime=4;")
        for bad in ({**b,"snippet_hash":"bad"},{**b,"path":"../settings.ts"},
                    {**b,"ref_id":"missing"}, {**b,"start_line":2,"end_line":2},
                    {**b,"after":"x"*33000}, {**b,"before":"wrong","snippet_hash":digest("wrong")}):
            with self.subTest(bad=tuple(k for k in bad if bad[k]!=b.get(k))):
                with self.assertRaises(HTTPException): self.preview(bad)
    def test_invalid_hypothetical_and_non_execution(self):
        r=self.preview(self.body("settings.ts",1,"export const waitTime = ;"))
        self.assertFalse(r["coverage"]["after_syntax_symbol_paired"]);self.assertEqual(r["status"],"PARTIAL")
        self.assertEqual(self.related(r),set())
        # A proposed top-level system action is never evaluated (even if syntactically valid).
        sentinel=self.root/"must-not-exist"
        r=self.preview(self.body("api.py",4,"    return __import__('pathlib').Path("+repr(str(sentinel))+").touch()"))
        self.assertFalse(sentinel.exists());self.assertFalse(r["target_execution"])
    def test_snapshot_source_tamper_and_wrong_ref(self):
        (self.root/"settings.ts").write_text("export const unrelated = 999;")
        index=build_source_index(self.root,self.manifest)
        with self.assertRaises(HTTPException):
            preview_index(index,self.manifest,self.body("settings.ts",1,"export const waitTime=4;"))


    def test_manual_line_selection_no_guessed_outer_ref_and_no_retry(self):
        path="public.js"
        text="export function tally(values){\n return values.map((value)=>value+1);\n}\nexport function other(){return 9;}\n"
        raw=text.encode('utf-8')
        (self.root/path).write_bytes(raw)
        manifest={**self.manifest,"files":[{"path":path,"size":len(raw),"sha256":sha256(raw).hexdigest()}]}
        index=build_source_index(self.root,manifest)
        outer=next(r for r in index.symbols.values() if r.symbol=="tally")
        original=text.splitlines()[1]
        b={"path":path,"start_line":2,"end_line":2,"before":original,"after":original.replace("+1","+2"),"snippet_hash":digest(original)}
        actual=preview_index(index,manifest,b)
        self.assertNotEqual(actual["source"]["ref_id"],outer.ref_id)
        self.assertEqual(actual["source"]["start_line"],2)
        self.assertEqual(actual["source"]["snippet_hash"],digest(original))
        with self.assertRaises(HTTPException):
            preview_index(index,manifest,{**b,"ref_id":outer.ref_id})
        with self.assertRaises(HTTPException):
            preview_index(index,manifest,{**b,"ref_id":"some-other-scope"})

    def test_actual_import_and_preview_service_scope(self):
        from shipready.api import create_app
        from shipready.v2_common import request_scope
        from fastapi.testclient import TestClient
        from unittest.mock import patch
        import os
        with TemporaryDirectory() as tmp, patch.dict(os.environ,{"SHIPREADY_DATA_DIR":tmp,"SHIPREADY_LIVE_ENABLED":"0","SHIPREADY_SOL_AGENT_ENABLED":"0"}):
            with TestClient(create_app(data_dir=Path(tmp))) as client:
                reply=client.post("/api/v2/projects/import",json={"name":"Public preview","mode":"static",
                    "files":[{"path":p,"content":s} for p,s in FILES.items()]})
                self.assertEqual(reply.status_code,201,reply.text)
                pid,rev=reply.json()["project_id"],reply.json()["revision"]
                with request_scope(Path(tmp)):
                    actual=preview_impact(pid,rev,self.body("settings.ts",1,"export const waitTime = 8000;"))
                    self.assertEqual(actual["project_id"],pid);self.assertEqual(actual["revision"],rev)
                    self.assertTrue(actual["coverage"]["source_snapshot_verified"])
                    self.assertTrue(any(p["changed_object"]["name"]=="waitTime" for p in actual["impact_paths"]))
                    with self.assertRaises(HTTPException):
                        preview_impact(pid,"missing-revision",self.body("settings.ts",1,"export const waitTime = 8000;"))
