from __future__ import annotations

import base64
import io
from pathlib import Path
import zipfile

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from shipready import v2_projects as projects
from shipready import v6_import_preflight as preflight
from shipready.v2_common import data_dir


@pytest.fixture()
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("SHIPREADY_DATA_DIR", str(tmp_path / "data"))
    return tmp_path


def payload(name="Generic project", files=None, **kwargs):
    files = files if files is not None else {"src/main.py": "def total(): return 1",
                                            ".env": "PRIVATE-IGNORED-VALUE"}
    return {"name":name,"mode":"source","files":[{"path":p,"content":v} for p,v in files.items()],**kwargs}


def zip_bytes(files):
    out=io.BytesIO()
    with zipfile.ZipFile(out,"w",zipfile.ZIP_DEFLATED) as z:
        for k,v in files.items(): z.writestr(k,v)
    return base64.b64encode(out.getvalue()).decode()


def assert_clean():
    stage = data_dir()/"v2_projects"/"staging"
    assert not stage.exists() or not list(stage.iterdir())


def client():
    app=FastAPI()
    app.include_router(preflight.router,prefix="/api/v6")
    app.include_router(projects.router,prefix="/api/v2")
    return TestClient(app)


def test_preflight_exact_bytes_then_actual_import_duplicate_history(store):
    c=client()
    req=payload()
    first=c.post("/api/v6/projects/import-preflight",json=req)
    assert first.status_code==200, first.text
    first=first.json()
    assert first["status"]=="READY_TO_IMPORT" and first["counts"]["retained_files"]==1
    assert first["counts"]["ignored_files"]==1 and not first["source_persisted"]
    assert not first["target_commands_executed"] and not first["service_probed"]
    assert first["requires_explicit_import"] and not first["actual_run"]
    assert "PRIVATE-IGNORED-VALUE" not in str(first) and ".env" not in str(first)
    assert projects.list_projects()==[]; assert_clean()
    a=c.post("/api/v2/projects/import",json=req).json()
    assert a["content_digest"]==first["content_digest"]
    b=projects.create_revision({"mode":"source","parent_revision":a["revision"],
                               "files":[{"path":"src/main.py","content":"def total(): return 2"}]},a["project_id"])
    # Exact historical original is not latest; ZIP/new name still detects it.
    req_zip={"name":"different display name","mode":"source",
             "zip_base64":zip_bytes({"src/main.py":"def total(): return 1",".env":"another excluded secret"})}
    preview=c.post("/api/v6/projects/import-preflight",json=req_zip).json()
    assert preview["status"]=="DUPLICATE_SNAPSHOT" and preview["content_digest"]==a["content_digest"]
    assert preview["duplicate_matches"]==[{"project_id":a["project_id"],"revision":a["revision"],
                                           "name":a["name"],"same_configuration":True}]
    assert projects.list_revisions(a["project_id"])==[b,a] and len(projects.list_projects())==1
    assert_clean()


def test_append_preflight_latest_version_explicit_and_same_manifest(store):
    a=projects.create_revision(payload())
    b=projects.create_revision({"mode":"source","parent_revision":a["revision"],
                                "files":[{"path":"src/main.py","content":"def total(): return 8"}]},a["project_id"])
    c=client(); path=f"/api/v6/projects/{a['project_id']}/revisions/import-preflight"
    req={"mode":"source","parent_revision":a["revision"],"files":[{"path":"src/main.py","content":"def total(): return 9"}]}
    response=c.post(path,json=req)
    assert response.status_code==409 and response.json()["detail"]["code"]=="STALE_PARENT"
    req["parent_revision"]=b["revision"]
    preview=c.post(path,json=req)
    assert preview.status_code==200 and preview.json()["parent_revision"]==b["revision"]
    assert preview.json()["target_project_id"]==a["project_id"]
    assert len(projects.list_revisions(a["project_id"]))==2
    assert c.post(path,json={**req,"name":"unexpected rename"}).status_code==422
    assert c.post("/api/v6/projects/import-preflight",json={**req,"name":"new project"}).status_code==422
    actual=projects.create_revision(req,a["project_id"])
    assert actual["content_digest"]==preview.json()["content_digest"] and actual["parent_revision"]==b["revision"]
    assert_clean()


def test_same_bytes_different_config_and_service_only_never_probed(store):
    files={"index.html":"<h1>Hi</h1>"}
    a=projects.create_revision(payload(files=files,mode="source"))
    ready=preflight.preflight_import(payload(files=files,mode="static"))
    assert ready["status"]=="DUPLICATE_SNAPSHOT"
    assert ready["duplicate_matches"][0]["same_configuration"] is False
    assert ready["readiness"]=="STATIC_ENTRY_READY_UNTESTED" and not ready["actual_run"]
    service={"name":"loopback target","mode":"service",
             "service":{"base_url":"http://127.0.0.1:17731","authorized":True}}
    one=projects.create_revision(service)
    same=preflight.preflight_import(service)
    assert same["status"]=="DUPLICATE_SNAPSHOT" and same["duplicate_matches"][0]["revision"]==one["revision"]
    other=preflight.preflight_import({**service,"service":{"base_url":"http://127.0.0.1:17732","authorized":True}})
    assert other["status"]=="READY_TO_IMPORT" and not other["service_probed"]
    assert "127.0.0.1" not in str(same) and "127.0.0.1" not in str(other)
    assert_clean()


def test_import_preflight_rejects_unsafe_and_oversized_payload_same_reader(store,monkeypatch):
    c=client(); route="/api/v6/projects/import-preflight"
    bad_paths=("C:/bad", "../escape", "a\\b", "NUL.txt")
    for p in bad_paths:
        assert c.post(route,json=payload(files={p:"x"})).status_code==422
        assert_clean()
    assert c.post(route,json=payload(files={"A.py":"x","a.py":"y"})).status_code==422
    assert c.post(route,json=payload(files={".env":"secret"})).status_code==422
    unsafe_zip={"name":"zip","mode":"source","zip_base64":zip_bytes({"../outside":"x"})}
    assert c.post(route,json=unsafe_zip).status_code==422
    assert c.post(route,json={**payload(),"zip_base64":zip_bytes({"x":"x"})}).status_code==422
    assert c.post(route,content=b'{}',headers={"content-type":"text/plain"}).status_code==415
    assert c.post(route,content=b'{"name":"a","name":"b","files":[]}',headers={"content-type":"application/json"}).status_code==422
    assert c.post(route+"?unexpected=1",json=payload()).status_code==422
    monkeypatch.setattr(projects,"MAX_FILE_BYTES",8)
    assert c.post(route,json=payload(files={"a.txt":"x"*9})).status_code==413
    assert c.post(route,json={"name":"zip","mode":"source","zip_base64":zip_bytes({"a.txt":"x"*9})}).status_code==413
    monkeypatch.setattr(projects,"MAX_BODY_BYTES",128)
    assert c.post(route,json=payload(files={"a.txt":"x"*400})).status_code==413
    assert projects.list_projects()==[]; assert_clean()


def test_tampered_prior_snapshot_cannot_claim_verified_duplicate(store):
    req=payload(files={"main.py":"def run():return 1"})
    a=projects.create_revision(req)
    root=projects.snapshot_root(a["project_id"],a["revision"])
    (root/"main.py").write_text("def run():return 9")
    result=preflight.preflight_import(req)
    assert not result["duplicate_matches"] and result["invalid_existing_count"]==1
    assert result["status"]=="READY_TO_IMPORT"
    assert len(projects.list_projects())==1
    assert_clean()


def test_history_match_limit_and_no_automatic_import(store,monkeypatch):
    req=payload(files={"main.py":"def run():return 1"})
    for i in range(3):
        projects.create_revision({**req,"name":f"Existing {i}"})
    monkeypatch.setattr(preflight,"_HISTORY_LIMIT",1)
    monkeypatch.setattr(preflight,"_SCAN_MATCH_LIMIT",2)
    result=preflight.preflight_import(req)
    assert len(result["duplicate_matches"])==1 and result["history_search_truncated"] is True
    assert len(projects.list_projects())==3 and result["requires_explicit_import"]
    assert_clean()


def test_unknown_program_preflight_does_not_execute_or_persist_source(store):
    raw=base64.b64encode(b"MZ-not-a-verified-program").decode()
    req={"name":"Program","mode":"source","files":[{"path":"program.exe","content_base64":raw}]}
    result=preflight.preflight_import(req)
    assert not result["can_run_hint"] and not result["target_commands_executed"] and not result["source_persisted"]
    assert projects.list_projects()==[]; assert_clean()
    assert "program.exe" not in str(result)
