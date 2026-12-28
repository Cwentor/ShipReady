"""V6.1 whole-project summary: real immutable synthetic snapshots, no target run."""
from __future__ import annotations
import json
from hashlib import sha256

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from shipready import v2_projects
from shipready import v61_project_analysis as analysis

# Independent generic asynchronous state fixture. The real platform's bounded
# syntax parser, not a model or sample-ID list, must discover candidates.
PANEL = """<template>
<button data-testid="refresh" @click="refresh">Read</button>
<p v-if="warning">{{ warning }}</p><p>{{ rows }}</p>
</template>
<script setup lang="ts">
import {ref} from 'vue';
import {read} from './transport';
const focused=ref(null);
const rows=ref([]);
const warning=ref('');
async function hydrate(){
 const picked=focused.value?.code;
 if(!picked)return;
 try {
  const result=await read(picked);
  if(focused.value?.code!==picked)return;
  rows.value=result.items;
 } catch(exc) {
  warning.value=String(exc);
 }
}
function refresh(){void hydrate();}
function background(){hydrate();}
function other(){return 9}
</script>
"""
TRANSPORT = "export async function read(code:string){const reply=await fetch('/fixture/read?code='+code);return reply.json();}\n"
API = """from fastapi import FastAPI
app=FastAPI()
@app.get('/fixture/read')
def fetch_record(code: str):
    return {'items': [code]}
@app.post('/fixture/create')
def create_record():
    return {'ok': True}
"""


@pytest.fixture()
def directory(tmp_path, monkeypatch):
    monkeypatch.setenv("SHIPREADY_DATA_DIR", str(tmp_path / "isolated-data"))
    return tmp_path


def project(files, **kwargs):
    return v2_projects.create_revision({"name":"Synthetic analysis", "mode":"source",
         "files":[{"path":path,"content":value} for path,value in files.items()], **kwargs})


def read(meta):
    result=analysis.get_project_analysis(meta["project_id"],meta["revision"])
    assert result["schema"] == analysis.SCHEMA
    assert (result["project_id"],result["revision"],result["content_digest"]) == (
        meta["project_id"],meta["revision"],meta["content_digest"])
    assert result["scope"]=="all"
    assert result["model_calls"]==0 and not result["target_execution"] and not result["auto_apply"]
    assert result["test_coverage"]["status"]=="NOT_EVALUATED"
    assert not result["test_coverage"]["runtime_coverage_confirmed"]
    return result


def test_full_project_no_keyword_actual_static_findings_and_six_sections(directory):
    files={"Panel.vue":PANEL,"transport.ts":TRANSPORT,"server.py":API,
           "other.py":"def unrelated():\n    return 9\n"}
    meta=project(files)
    result=read(meta)
    assert result["profile"]["stacks"]
    modules={m["path"]:m for m in result["modules"]}
    assert set(files).issubset(modules)
    assert modules["other.py"]["priority"]!="HIGH"
    functions=[f for m in modules.values() for f in m["functions"]]
    assert {"hydrate","other","fetch_record","create_record","unrelated"}.issubset({f["symbol"] for f in functions})
    assert all(f["test_status"]=="NOT_MEASURED" and f["candidate_only"] for f in functions)
    assert result["doubts"], "the real finite async syntax scan should identify this generic mechanism"
    for item in result["doubts"]:
        assert item["evidence_kind"]=="STATIC_HYPOTHESIS"
        assert not item["confirmed_defect"] and not item["runtime_execution_confirmed"]
        assert item["screenshot_status"]=="NOT_OBSERVED"
        assert item["source_ref"]["path"]=="Panel.vue"
        assert item["source_ref"]["source_file_sha256"]==sha256(PANEL.encode()).hexdigest()
        assert item["source_ref"]["symbol"]=="hydrate"
        assert item["feature_id"] is not None
        assert all(item[k] for k in ("problem","possible_impact","possible_cause","suggested_change","related_impact","how_to_verify"))
        assert item["id"] in modules["Panel.vue"]["doubt_ids"]
        assert not item["auto_apply"] and item["oracle_status"]=="NEEDS_USER_APPROVAL"
        assert "lines" not in item["source_ref"]
    assert modules["Panel.vue"]["priority"] in {"HIGH","MEDIUM"}
    bound=next(f for f in modules["Panel.vue"]["functions"] if f["symbol"]=="hydrate")
    assert bound["priority"] in {"HIGH","MEDIUM"} and bound["doubt_ids"]
    assert next(f for f in modules["other.py"]["functions"] if f["symbol"]=="unrelated")["priority"]=="NORMAL"
    assert all(h["evidence_kind"]=="STATIC_TEST_PLANNING_HINT" and not h["runtime_execution_confirmed"]
               for h in modules["server.py"]["review_focus"])
    assert any(h["kind"]=="api_mutation" and h["method"]=="POST" for h in modules["server.py"]["review_focus"])
    assert modules["server.py"]["priority"]=="MEDIUM"
    assert result["test_coverage"]["known_functions"]==result["test_coverage"]["unverified_functions"]


def test_exact_old_revision_wrong_project_and_scope_parameter(directory):
    old=project({"first.py":"def before():\n    return 1\n"})
    new=v2_projects.create_revision({"parent_revision":old["revision"],"mode":"source",
        "files":[{"path":"first.py","content":"def after():\n    return 2\n"}]},old["project_id"])
    app=FastAPI();app.include_router(analysis.router)
    with TestClient(app) as client:
        url=f"/api/v6/projects/{old['project_id']}/revisions/"
        r=client.get(url+old["revision"]+"/project-analysis")
        assert r.status_code==200
        result=r.json()
        assert result["revision"]==old["revision"] and result["content_digest"]==old["content_digest"]
        assert any(f["symbol"]=="before" for m in result["modules"] for f in m["functions"])
        assert not any(f["symbol"]=="after" for m in result["modules"] for f in m["functions"])
        latest=client.get(url+new["revision"]+"/project-analysis").json()
        assert latest["revision"]==new["revision"]
        assert any(f["symbol"]=="after" for m in latest["modules"] for f in m["functions"])
        assert client.get(url+"missing/project-analysis").status_code==404
        assert client.get(url+old["revision"]+"/project-analysis?scope=arbitrary").status_code==422
        assert client.get("/api/v6/projects/other/revisions/"+old["revision"]+"/project-analysis").status_code==404


def test_sensitive_identifiers_not_emitted_and_source_only_not_executed(directory):
    secret="synthetic-never-show-7B5A9"
    panel=PANEL.replace("picked","tokenHandle").replace(".code",".secretCode")
    meta=project({"Panel.vue":panel,"transport.ts":TRANSPORT,
                  "safe.py":f"def secretToken():\n    return {secret!r}\n",
                  "credential_data.js":"function internalRead(){return 1}\n"})
    result=read(meta)
    payload=json.dumps(result,ensure_ascii=False)
    for value in (secret,"secretToken","tokenHandle","secretCode","credential_data.js"):
        assert value not in payload
    assert result["coverage"]["redacted_identifier_count"]>0
    assert not result["doubts"], "sensitive source cannot be promoted to a guessed defect"
    assert result["status"]=="PARTIAL"


def test_file_only_and_no_fake_functions(directory):
    meta=project({"notes.txt":"Synthetic documentation only. No application source."})
    result=read(meta)
    assert result["status"]=="UNSUPPORTED"
    assert result["doubts"]==[]
    assert result["test_coverage"]["known_functions"]==0
    assert result["coverage"]["snapshot_files"]==1
    assert result["coverage"]["semantic_rule_status"]=="UNSUPPORTED"


def test_large_project_discloses_real_index_and_output_limits(directory):
    files={f"code/module_{i:03d}.py":f"def compute_{i}():\n    return {i}\n" for i in range(165)}
    meta=project(files)
    result=read(meta)
    cov=result["coverage"]
    assert result["status"]=="PARTIAL"
    assert cov["snapshot_files"]==165
    assert cov["unscanned_source_count"]>=5
    assert cov["source_candidates"]==165
    assert cov["scanned_files"]<=cov["source_limits"]["source_files"]
    assert len(result["modules"])<=analysis.MAX_MODULES
    assert cov["omitted_module_count"]>0
    assert cov["not_scanned_paths"] and all(p in files for p in cov["not_scanned_paths"])
    assert cov["omitted_function_count"]>0
    assert result["test_coverage"]["known_functions"]==result["test_coverage"]["unverified_functions"]
    assert not result["doubts"]  # unsupported semantic language isn't a clean bill of health


def test_tampered_snapshot_never_returns_verified_summary(directory):
    meta=project({"check.py":"def total():\n    return 1\n"})
    root=v2_projects.snapshot_root(meta["project_id"],meta["revision"])
    (root/"check.py").write_bytes(b"def changed():\n    return 2\n")
    with pytest.raises(HTTPException) as exc:
        analysis.get_project_analysis(meta["project_id"],meta["revision"])
    assert exc.value.status_code==409
