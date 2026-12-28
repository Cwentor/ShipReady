"""Public, independently invented fixtures. Never run any target source."""
from __future__ import annotations
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import os

from shipready.source_index import build_source_index
from shipready.v6_source_review import review_index, review_source

def source(*, success_guard=True, error_guard=False, seq=False, safe_lock=False, one_entry=False, rename=False):
    focus="focus" if not rename else "pocket"
    rows="rows" if not rename else "ledger"
    error="warning" if not rename else "notice"
    fn="hydrate" if not rename else "unroll"
    key="key" if not rename else "component"
    guard=f"if({focus}.value?.code!=={key}"+(" || stamp!==generation" if seq else "")+")return;"
    return f"""<template>
<button data-testid="reload" @click="choose">Load</button><p v-if="{error}">{{{{ {error} }}}}</p><p>{{{{ {rows} }}}}</p>
<button data-testid="other" @click="unrelated">Other</button>
</template>
<script setup lang="ts">
import {{ref}} from 'vue';
import {{read}} from './transport';
const {focus}=ref(null);
const {rows}=ref([]);
const {error}=ref('');
const busy=ref(false);
let generation=0;
async function {fn}(){{
 const {key}={focus}.value?.code;
 if(!{key})return;
 {"if(busy.value)return; busy.value=true;" if safe_lock else ""}
 {"const stamp=++generation;" if seq else ""}
 try{{
  const [result,aux]=await Promise.all([read({key}),read({key})]);
  {guard if success_guard else ""}
  {rows}.value=result.items;
 }}catch(exc){{
  {guard if error_guard else ""}
  {error}.value=String(exc);
 }}
}}
function choose(){{{fn}();}}
{"function timer(){"+fn+"();}" if not one_entry else ""}
function unrelated(){{console.log('public');}}
</script>
"""

def bundle(tmp,files,*,corrupt=None):
    rows=[]
    for name,text in files.items():
        p=Path(tmp)/name;p.parent.mkdir(parents=True,exist_ok=True);data=text.encode("utf-8");p.write_bytes(data)
        rows.append({"path":name,"size":len(data),"sha256":sha256(data).hexdigest() if name!=corrupt else "0"*64})
    manifest={"project_id":"p-public","revision":"r-public","content_digest":"public-test",
              "files":rows,"source_binding":"unverified","mode":"combined"}
    return build_source_index(Path(tmp),manifest),manifest

def run(files,*,cases=None,selected=None,ref_scope=None,corrupt=None):
    with TemporaryDirectory() as tmp:
        index,m=bundle(tmp,files,corrupt=corrupt)
        refs=None if ref_scope is None else {s.ref_id for s in index.symbols.values() if s.symbol in ref_scope}
        return review_index(index,m,set(selected or files),cases=cases,source_ref_ids=refs)

TRANSPORT="""export async function read(code:string){
 const response=await fetch(`/service/read?code=${code}`);
 return response.json();
}"""
BACKEND="""from fastapi import FastAPI
app=FastAPI()
@app.get('/service/read')
def endpoint(code:str):return {"items":[code]}
"""

def approved(cid,target):
    return {"project_id":"p-public","case_id":cid,"case_version":4,"review_state":"approved",
            "steps":[{"step_id":"tap","action":"click","target":{"test_id":target}}],
            "assertions":[{"kind":"visible","target":{"test_id":target}}]}


class SourceReviewV6(unittest.TestCase):
    def assert_static(self,r):
        self.assertFalse(r["target_execution"]);self.assertFalse(r["auto_apply"]);self.assertEqual(r["model_calls"],0)
        self.assertFalse(r["coverage"]["runtime_coverage_confirmed"])
        for f in r["findings"]:
            self.assertEqual(f["evidence_kind"],"STATIC_HYPOTHESIS");self.assertFalse(f["confirmed_defect"])
            self.assertEqual(f["source"]["evidence_kind"],"VERIFIED_SOURCE");self.assertTrue(f["source"]["snapshot_bytes_verified"])
            self.assertFalse(f["runtime_execution_confirmed"]);self.assertEqual(f["screenshot_status"],"NOT_OBSERVED")
            self.assertFalse(f["recommendation"]["auto_apply"])
            for p in f["impact_paths"]:self.assertFalse(p["runtime_execution_confirmed"])

    def test_two_generic_late_response_mechanisms_with_exact_source_and_state_use(self):
        for rename in (False,True):
            with self.subTest(rename=rename):
                text=source(rename=rename)
                files={"Panel.vue":text,"transport.ts":TRANSPORT,"server.py":BACKEND}
                r=run(files,cases=[approved("associated","reload"),approved("unrelated","other")])
                self.assert_static(r)
                ids={f["rule_id"] for f in r["findings"]}
                self.assertEqual(ids,{"ASYNC_IDENTITY_ONLY_SUCCESS","ASYNC_MISSING_ERROR_SCOPE"},r)
                self.assertEqual(len({f["group_id"] for f in r["findings"]}),1)
                for f in r["findings"]:
                    src=f["source"]
                    self.assertEqual(src["path"],"Panel.vue");self.assertEqual(src["source_file_sha256"],sha256(text.encode()).hexdigest())
                    expected="\n".join(text.splitlines()[src["start_line"]-1:src["end_line"]])
                    self.assertEqual(src["snippet_hash"],sha256(expected.encode()).hexdigest())
                    self.assertTrue(any(p["behavior"]["kind"]=="page_function" and
                        [s["kind"] for s in p["relation"]["steps"]][-1]=="template_state_read_candidate"
                        for p in f["impact_paths"]))
                    self.assertEqual(f["regression_suggestions"]["precise_case_versions"],{"associated":4})
                    self.assertNotIn("unrelated",f["regression_suggestions"]["precise_case_versions"])
                    self.assertTrue(f["structural_facts"]["call_candidates"])
                    self.assertIn(0,f["structural_facts"]["call_candidates"][0]["argument_positions"])

    def test_template_collection_binding_and_unreachable_control(self):
        text=source().replace('<p>{{ rows }}</p>','<p v-for="item in rows">{{ item.title }}</p>')
        r=run({"Panel.vue":text,"transport.ts":TRANSPORT})
        self.assert_static(r)
        self.assertTrue(any(p["behavior"]["kind"]=="page_function" and
            p["relation"]["steps"][-1]["kind"]=="template_state_read_candidate"
            and "v-for source" in str(p) for f in r["findings"] for p in f["impact_paths"]))
        for text in (source().replace('const key=focus.value?.code;','return; const key=focus.value?.code;'),
                     source().replace('rows.value=result.items','return; rows.value=result.items')):
            r=run({"Panel.vue":text,"transport.ts":TRANSPORT})
            self.assertEqual(r["findings"],[])

    def test_arbitrary_member_and_multiple_request_attributes_positive_guard(self):
        for member in ("serialNumber", "recordCode", "widgetName"):
            with self.subTest(member=member):
                fixture=source(rename=True).replace("?.code", "?.%s"%member)
                fixture=fixture.replace("const component=pocket.value?.%s;"%member,
                    "const component=pocket.value?.%s; const tier=pocket.value?.tier;"%member)
                fixture=fixture.replace("read(component)", "read(component, tier)")
                static_guard="if(pocket.value?.%s!==component)return;"%member
                fixture=fixture.replace(static_guard+"\n  ledger.value=result.items;",
                    "if(pocket.value?.%s===component){ledger.value=result.items;}"%member)
                r=run({"Panel.vue":fixture,"transport.ts":TRANSPORT});self.assert_static(r)
                self.assertEqual({f["rule_id"] for f in r["findings"]},
                    {"ASYNC_IDENTITY_ONLY_SUCCESS","ASYNC_MISSING_ERROR_SCOPE"},r)
                self.assertTrue(all(f["structural_facts"]["captured_parameter"]["current"]=="pocket.value."+member for f in r["findings"]))
                for negative in (
                    fixture.replace("?.%s===component"%member,"?.unrelated===component"),
                    fixture.replace("pocket.value?.%s"%member,"pocket.value[dynamicField]"),
                    fixture.replace("component){ledger","component && pocket.value?.tier===tier){ledger"),
                ):
                    r=run({"Panel.vue":negative,"transport.ts":TRANSPORT});self.assert_static(r)
                    self.assertEqual(r["findings"],[])
        fixture=source(seq=True,error_guard=True).replace(
            "if(focus.value?.code!==key || stamp!==generation)return;\n  rows.value=result.items;",
            "if(focus.value?.code===key && stamp===generation){rows.value=result.items;}")
        r=run({"Panel.vue":fixture,"transport.ts":TRANSPORT});self.assert_static(r)
        self.assertEqual(r["findings"],[])

    def test_sensitive_member_reason_without_relaxing_refusal(self):
        text=source().replace("?.code","?.privateCredential")
        r=run({"Panel.vue":text,"transport.ts":TRANSPORT});self.assert_static(r)
        self.assertEqual(r["findings"],[])
        self.assertIn("SENSITIVE_IDENTIFIER_OMITTED",{x.get("reason") for x in r["unknowns"] if isinstance(x,dict)})
        self.assertNotIn("privateCredential",str(r))

    def test_void_source_call_and_exact_template_entry_without_target_id(self):
        fixture=source(one_entry=True,rename=True).replace('data-testid="reload" @click="choose"','@click="void unroll()"')
        fixture=fixture.replace("function choose(){unroll();}","function choose(){void unroll();}")
        r=run({"Panel.vue":fixture,"transport.ts":TRANSPORT});self.assert_static(r)
        self.assertEqual({f["rule_id"] for f in r["findings"]},{"ASYNC_IDENTITY_ONLY_SUCCESS","ASYNC_MISSING_ERROR_SCOPE"},r)
        for f in r["findings"]:
            entries=f["structural_facts"]["entry_sites"]
            self.assertTrue(any(e["kind"]=="call_site" and e["invocation_form"]=="void_call" for e in entries))
            self.assertTrue(any(e["kind"]=="template_event_candidate" for e in entries))
        for negative in (
            fixture.replace('void unroll()"','void unrelated()"'),
            fixture.replace('void unroll()"','dynamicHandler()"'),
            fixture.replace('void unroll()"','unroll(dynamicValue)"'),
            fixture.replace('@click="void unroll()"','v-for="unroll in list" @click="void unroll()"'),
            fixture.replace('@click="void unroll()"','data-testid="shadow" v-for="unroll in list" @click="unroll"'),
            fixture.replace("function choose(){void unroll();}","function choose(unroll){void unroll();}"),
            fixture.replace('@click="void unroll()"','@click.once="void unroll()"'),
        ):
            with self.subTest(digest=sha256(negative.encode()).hexdigest()[:10]):
                r=run({"Panel.vue":negative,"transport.ts":TRANSPORT});self.assert_static(r)
                self.assertEqual(r["findings"],[],r)

    def test_both_identity_and_epoch_guard_protected(self):
        r=run({"Panel.vue":source(seq=True,error_guard=True),"transport.ts":TRANSPORT})
        self.assert_static(r);self.assertEqual(r["findings"],[])

    def test_success_guard_missing_is_separate_hypothesis(self):
        r=run({"Panel.vue":source(success_guard=False),"transport.ts":TRANSPORT})
        self.assert_static(r);self.assertEqual({f["rule_id"] for f in r["findings"]},
            {"ASYNC_MISSING_SUCCESS_SCOPE","ASYNC_MISSING_ERROR_SCOPE"})

    def test_explicit_serialization_and_unknown_guard_abstain(self):
        for text in (source(safe_lock=True),source().replace("if(focus.value?.code!==key)return;","if(!stillCurrent(key))return;"),
                     source().replace("const [result,aux]","const controller=new AbortController(); const [result,aux]")):
            with self.subTest(text_sha=sha256(text.encode()).hexdigest()[:10]):
                r=run({"Panel.vue":text,"transport.ts":TRANSPORT});self.assert_static(r);self.assertEqual(r["findings"],[])
                self.assertTrue(r["unknowns"])

    def test_no_static_repeatable_entry_cannot_assume_overlap(self):
        text=source(one_entry=True).replace('data-testid="reload" @click="choose"','data-testid="reload"')
        r=run({"Panel.vue":text,"transport.ts":TRANSPORT})
        self.assert_static(r);self.assertEqual(r["findings"],[])
        self.assertTrue(any(isinstance(x,dict) and x.get("reason")=="REENTRY_OR_BINDING_UNKNOWN" for x in r["unknowns"]))

    def test_property_name_literal_shadow_and_capture_not_used_are_not_matches(self):
        for text in (source().replace("read(key)","read({key:'constant'})"),
                     source().replace("async function hydrate(){","async function hydrate(focus){"),
                     source().replace("rows.value=result.items","const rows=ref([]); rows.value=result.items")):
            with self.subTest(digest=sha256(text.encode()).hexdigest()[:8]):
                r=run({"Panel.vue":text,"transport.ts":TRANSPORT});self.assert_static(r);self.assertEqual(r["findings"],[])

    def test_scope_exact_reference_renamed_file_and_unrelated_control(self):
        files={"renamed/Panel.vue":source(rename=True),"transport.ts":TRANSPORT,"unrelated.js":"export const number=7;"}
        selected=run(files,selected={"unrelated.js"});self.assertEqual(selected["findings"],[])
        ref=run(files,ref_scope={"unrelated"});self.assertEqual(ref["findings"],[])
        unknown=run(files,ref_scope={"absent"});self.assertEqual(unknown["status"],"UNSUPPORTED");self.assertEqual(unknown["findings"],[])
        requested=run(files,selected={"renamed/Panel.vue"},ref_scope={"unroll"})
        self.assertEqual(len(requested["findings"]),2)

    def test_no_source_executable_and_tampered_hash(self):
        r=run({"tool.exe":"not executed"})
        self.assertEqual(r["status"],"UNSUPPORTED");self.assertEqual(r["findings"],[])
        r=run({"Panel.vue":source(),"transport.ts":TRANSPORT},corrupt="Panel.vue")
        self.assertEqual(r["findings"],[]);self.assertTrue(r["coverage"]["omitted_file_count"])

    def test_build_dependency_files_are_not_scanned_and_python_limit_explicit(self):
        files={"dist/Panel.vue":source(),"backend.py":"def normal():return 1\n","README.md":"public"}
        r=run(files)
        self.assertEqual(r["findings"],[]);self.assertEqual(r["status"],"UNSUPPORTED")
        self.assertIn("DEPENDENCY_OR_BUILD_OUTPUT",{x["reason"] for x in r["coverage"]["omitted_files"]})
        self.assertIn("STATIC_GRAPH_ONLY_RULE_UNSUPPORTED_LANGUAGE",{x["reason"] for x in r["coverage"]["omitted_files"]})


class FeatureScopeIntegrationV6(unittest.TestCase):
    def test_public_project_import_feature_and_source_review_service(self):
        # Production feature tree contract, not a fabricated caller scope.
        from shipready.api import create_app
        from shipready.v2_common import request_scope
        from shipready.v6_feature_tree import get_feature_tree
        from fastapi.testclient import TestClient
        with TemporaryDirectory() as tmp,patch.dict(os.environ,{"SHIPREADY_DATA_DIR":tmp,"SHIPREADY_LIVE_ENABLED":"0","SHIPREADY_SOL_AGENT_ENABLED":"0"}):
            with TestClient(create_app(data_dir=Path(tmp))) as client:
                files=[{"path":"Panel.vue","content":source()},{"path":"transport.ts","content":TRANSPORT},{"path":"unrelated.js","content":"function never(){return 1;}"}]
                reply=client.post("/api/v2/projects/import",json={"name":"Independent public V6 source review","mode":"static","files":files})
                self.assertEqual(reply.status_code,201,reply.text)
                project=reply.json();pid,rev=project["project_id"],project["revision"]
                with request_scope(Path(tmp)):
                    tree=get_feature_tree(pid,rev)
                    def flatten(nodes):
                        for node in nodes:
                            yield node
                            yield from flatten(node.get("children",[]))
                    leaves=list(flatten(tree["nodes"]))
                    root_review=review_source(pid,rev)
                    self.assertEqual(len(root_review["findings"]),2)
                    ref_id=root_review["findings"][0]["source"]["ref_id"]
                    leaf=next(n for n in leaves if n["kind"]=="feature" and ref_id in n["source_ref_ids"])
                    scoped=review_source(pid,rev,"feature:"+leaf["id"])
                    self.assertEqual(scoped["feature_id"],leaf["id"])
                    self.assertEqual({f["source"]["ref_id"] for f in scoped["findings"]},{ref_id})
                    control=review_source(pid,rev,"file:unrelated.js")
                    self.assertFalse(control["findings"])
                    self.assertFalse(control["target_execution"])
                    # Reject invalid path or foreign feature IDs; never expand.
                    from fastapi import HTTPException
                    for scope in ("file:../private","file:absent.js","feature:ft_"+"0"*32):
                        with self.assertRaises(HTTPException): review_source(pid,rev,scope)
