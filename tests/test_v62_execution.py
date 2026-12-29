"""Fixed demo pipeline tests; real browser lane opt-in and never uses personal data."""
from pathlib import Path
import os
import time

import pytest
from fastapi.testclient import TestClient

from shipready.api import create_app
from shipready.v2_common import request_scope
from shipready import v62_execution as qa

BASE = "http://127.0.0.1:7861"
ROUTE = "/api/v6/demo/qa-flow"


def _client(path: Path, mode="demo"):
    return TestClient(create_app(data_dir=path,auth_mode=mode),base_url=BASE,client=("127.0.0.1",50000))


def _headers(c):
    r = c.get("/api/v6/auth/session")
    assert r.status_code == 200
    return {"Origin": BASE, "X-ShipReady-CSRF": r.json()["csrf_token"]}


def _demo(c):
    r=c.post("/api/v6/auth/demo-enter",json={},headers=_headers(c))
    assert r.status_code == 200, r.text
    assert r.json()["authenticated"] is True


def _await(c):
    deadline=time.monotonic()+50
    while time.monotonic()<deadline:
        r=c.get(ROUTE+"/status")
        assert r.status_code==200,r.text
        result=r.json()
        if result["stage"] not in ("PREPARING","QUEUED","RUNNING"):
            return result
        time.sleep(.15)
    pytest.fail("actual demo browser remained active beyond 50s")


def test_prepare_and_immutable_rerun_bindings(tmp_path):
    with request_scope(tmp_path):
        assert qa._claim()=="new"
        assert qa._claim() is None
        try:
            row, approved=qa._prepare(qa._load())
            assert row["counts"]=={"documents":1,"functional_points":4,
                "generated_cases":3,"pending_points":1,"approved_cases":3}
            assert row["evaluation"]["generation_accuracy"]["percent"]==100
            assert row["evaluation"]["requirement_coverage"]["percent"]==75
            assert len(qa._reverify(row))==3
            row["cases"][0]["definition"]["assertions"][0]["expected"]="fake"
            with pytest.raises(ValueError): qa._reverify(row)
        finally:
            qa._PREPARING.discard(tmp_path.resolve())


def test_stale_preparation_cannot_create_second_project(tmp_path):
    with request_scope(tmp_path):
        assert qa._claim()=="new"
        qa._PREPARING.discard(tmp_path.resolve())  # process restart simulation
        view=qa._view(qa._load())
        assert view["stage"]=="BLOCKED" and view["can_rerun"] is False
        assert qa._claim() is None


def test_route_isolation_and_empty_body_only(tmp_path):
    with _client(tmp_path/"demo") as c:
        assert c.get(ROUTE+"/status").status_code==401
        _demo(c)
        assert c.get(ROUTE+"/status").json()["stage"]=="IDLE"
        assert c.post(ROUTE+"/run",json={}).status_code==403
        assert c.post(ROUTE+"/run",json={"project_id":"outside"},headers=_headers(c)).status_code==422
        assert c.post(ROUTE+"/run?target=arbitrary",json={},headers=_headers(c)).status_code==422
        assert c.get(ROUTE+"/status",headers={"X-Forwarded-For":"127.0.0.1"}).status_code==403
        assert c.post("/api/v2/runs",json={},headers=_headers(c)).status_code==403
        assert c.get(ROUTE+"/status").json()["stage"]=="IDLE"
    with _client(tmp_path/"personal","personal") as c:
        p=c.post("/api/v6/auth/setup",json={"username":"synthetic.test","password":"fixed-test-password-long"},
                 headers=_headers(c))
        assert p.status_code==200
        assert c.get(ROUTE+"/status").status_code==403
        assert c.post(ROUTE+"/run",json={},headers=_headers(c)).status_code==403


@pytest.mark.skipif(os.environ.get("SHIPREADY_V62_REAL_BROWSER")!="1",
                    reason="Explicit real-browser integration lane")
def test_actual_two_runs_reuse_project_and_distinct_runtime_evidence(tmp_path):
    with _client(tmp_path/"demo") as c:
        _demo(c)
        first=c.post(ROUTE+"/run",json={},headers=_headers(c))
        assert first.status_code==200,first.text
        row=_await(c)
        assert row["stage"]=="COMPLETE",row
        assert row["execution"]["status"]=="FAIL"
        assert row["execution"]["case_status_counts"]=={"PASS":2,"FAIL":1}
        obs=[(o["status"],o["expected"],o["actual"]) for o in row["execution"]["observations"]
             if o["status"] in {"PASS","FAIL"}]
        assert obs==[("PASS","Saved","Saved"),("PASS","Hello Ada","Hello Ada"),("FAIL","Required","Missing")]
        assert row["evaluation"]["generation_accuracy"]["percent"]==100
        assert row["evaluation"]["requirement_coverage"]["percent"]==75
        assert len(row["execution"]["evidence"])>=3
        evidence=row["execution"]["evidence"][0]
        assert c.get(evidence["url"]).status_code==200
        previous=row["execution"]["run_id"]
        project=row["project_id"]; case_ids={r["case_id"] for r in row["cases"]}
        again=c.post(ROUTE+"/run",json={},headers=_headers(c))
        assert again.status_code==200,again.text
        latest=_await(c)
        assert latest["stage"]=="COMPLETE",latest
        assert latest["execution"]["run_id"]!=previous
        assert latest["project_id"]==project
        assert {r["case_id"] for r in latest["cases"]}==case_ids
        assert latest["history_run_ids"]==[previous,latest["execution"]["run_id"]]
        assert latest["execution"]["case_status_counts"]=={"PASS":2,"FAIL":1}