"""Actual authenticated ShipReady HTTP surface and real synthetic Chromium.

The frozen baseline does not yet include the additive router in create_app;
testing mounts that same router before the real app catch-all while preserving
real middleware, auth, project/case store and lifespan. After main integration
the tests automatically use create_app's explicit runtime argument directly.
"""
from __future__ import annotations

from contextlib import asynccontextmanager, contextmanager
from hashlib import sha256
import inspect
import json
import os
from pathlib import Path
import time
import socket
from threading import Thread

import httpx
import uvicorn

from fastapi.testclient import TestClient
import pytest

from shipready.api import create_app
from shipready.v2_common import request_scope
from shipready.v2_projects import create_revision
from shipready.v2_cases import create_case, case_approve
from shipready import v6_owner_registration as owner
from shipready.v6_owner_driver import SyntheticOwnerTaskDriver, create_private_synthetic_directory
from shipready.v6_owner_task_api import OwnerTaskApiRuntime, create_router
from test_v6_owner_registration import Drill, oid

BROWSER=os.environ.get("SHIPREADY_CHROMIUM_EXECUTABLE")
ORIGIN="http://127.0.0.1:7860"
PASSWORD="synthetic-owner-api-pass-2026"


def mounted(directory, runtime=None, auth_mode="personal"):
    args={"data_dir":directory,"auth_mode":auth_mode}
    if runtime is not None:
        args["v6_owner_registry"]=runtime.registry
    if "v6_owner_task_runtime" in inspect.signature(create_app).parameters:
        return create_app(**args,v6_owner_task_runtime=runtime)
    app=create_app(**args)
    original=list(app.router.routes)
    app.include_router(create_router(runtime))
    added=app.router.routes[len(original):]
    index=next(i for i,r in enumerate(original) if getattr(r,"path",None)=="/{resource:path}")
    app.router.routes[:]=original[:index]+added+original[index:]
    lifespan=app.router.lifespan_context
    @asynccontextmanager
    async def lifecycle(application):
        async with lifespan(application):
            try:yield
            finally:
                if runtime is not None:await runtime.shutdown()
    app.router.lifespan_context=lifecycle
    return app



@contextmanager
def live_http(app):
    """Real local TCP HTTP to the actual ShipReady application."""
    sock=socket.socket(socket.AF_INET,socket.SOCK_STREAM)
    sock.bind(("127.0.0.1",0))
    sock.listen(128)
    port=sock.getsockname()[1]
    server=uvicorn.Server(uvicorn.Config(app,host="127.0.0.1",port=port,
                           access_log=False,log_level="warning",lifespan="on"))
    thread=Thread(target=server.run,kwargs={"sockets":[sock]},daemon=True)
    thread.start()
    try:
        deadline=time.monotonic()+10
        while not server.started and thread.is_alive() and time.monotonic()<deadline:
            time.sleep(.02)
        assert server.started,"real ShipReady loopback server did not start"
        with httpx.Client(base_url=f"http://127.0.0.1:{port}",trust_env=False,
                          follow_redirects=False,timeout=15) as client:
            assert client.get("/api/health").status_code==200
            yield client
    finally:
        server.should_exit=True
        thread.join(timeout=15)
        sock.close()
        assert not thread.is_alive(),"actual ShipReady server did not stop"

def login(client, *, mode="personal", action="setup"):
    state=client.get("/api/v6/auth/session")
    assert state.status_code==200
    headers={"Origin":str(client.base_url).rstrip("/"),"X-ShipReady-CSRF":state.json()["csrf_token"]}
    credentials=({"username":"demo.viewer","password":"demo-only"} if mode=="demo"
                 else {"username":"test.owner","password":PASSWORD})
    response=client.post("/api/v6/auth/"+action,json=credentials,headers=headers)
    assert response.status_code==200,response.text
    return {"Origin":headers["Origin"],"X-ShipReady-CSRF":client.get("/api/v6/auth/session").json()["csrf_token"]}


def fixture(tmp_path, *, variant="fault", task_kind="DETAIL_RACE", actual_mode="SYNTHETIC"):
    directory=tmp_path/"data"
    with request_scope(directory):
        project=create_revision({"name":"synthetic scoped owner test","mode":"static","entry":"index.html",
                                 "files":[{"path":"index.html","content":"<!doctype html><output data-testid='value'>A-190</output>"}]})
        case=create_case({"project_id":project["project_id"],"title":"Synthetic race scope",
                          "requirement_refs":["SYNTHETIC-RACE"],"preconditions":[],"steps":[{"action":"open"}],
                          "assertions":[{"kind":"text","target":{"test_id":"value"},"expected":"A-190"}],
                          "oracle_source":"Fixed synthetic reference: current test value is A-190, not owner business proof."})
        case=case_approve(case["case_id"],{})
        ledger=owner.OwnerTaskLeaseLedger()
    d=Drill(task_kind=task_kind,mode=actual_mode,check_result="CONTRACT_DRILL_ONLY" if actual_mode=="SYNTHETIC" else "OBSERVED_PASS")
    d.scope.update({"project_id":project["project_id"],"revision":project["revision"],
                    "case_id":case["case_id"],"case_version":case["case_version"],"rule_digest":case["rule_digest"]})
    # Local sealed synthetic authority only. Replace the drill's random
    # fixture scope with actual immutable project+approved case data.
    approval=json.loads(d.approvals[d.approval_ref].raw)
    approval["scope"]=dict(d.scope)
    d.approval_hash=d.seal(d.approvals,d.approval_ref,"v6_owner_task_approval",approval)
    qualification=json.loads(d.qualifications[d.qual_ref].raw)
    qualification.update(scope=dict(d.scope),approval_digest=d.approval_hash)
    for name,ref in qualification["checks"].items():
        check=json.loads(d.qualifications[ref["evidence_id"]].raw)
        check["approval_digest"]=d.approval_hash
        ref["evidence_digest"]=d.seal(d.qualifications,ref["evidence_id"],"v6_owner_task_isolation_check",check)
    d.qual_hash=d.seal(d.qualifications,d.qual_ref,"v6_owner_task_qualification",qualification)
    work=tmp_path/"disposable"
    create_private_synthetic_directory(work)
    driver=SyntheticOwnerTaskDriver(work,expected_scope=d.scope,expected_aliases=d.common,
                        chromium_executable=Path(BROWSER),variant=variant)
    registry=owner.OwnerTaskRegistry(approval_reader=d.approvals.get,qualification_reader=d.qualifications.get,
                           scope_reader=d.current,lease_claim=ledger.claim,lease_verify=ledger.verify,
                           driver=driver,clock=lambda:d.now)
    d.registry=registry
    registration=d.register()
    return directory,driver,d,registration


def base(scope):
    return f"/api/v6/projects/{scope['project_id']}/revisions/{scope['revision']}/owner-task-runs"


def finish(client,url):
    deadline=time.monotonic()+35
    while time.monotonic()<deadline:
        result=client.get(url)
        assert result.status_code==200,result.text
        data=result.json()
        if data["status"] in ("COMPLETED_REFERENCE_ONLY","BLOCKED","CANCELLED"):
            return data
        time.sleep(.08)
    raise AssertionError("actual run did not terminate")


@pytest.mark.skipif(not BROWSER,reason="explicit sandbox browser executable required")
def test_http_actual_seven_phase_and_verified_png(tmp_path):
    directory,driver,d,registration=fixture(tmp_path,variant="fault")
    runtime=OwnerTaskApiRuntime(d.registry,{registration["registration_id"]:driver},data_directory=directory)
    route=base(d.scope)
    payload=d.payload(registration)
    with live_http(mounted(directory,runtime)) as c:
        assert c.post(route,json=payload).status_code==401
        headers=login(c)
        assert c.post(route,json=payload).status_code==403
        for extra in ("url","command","path","password","credentials","report","plan_digest","rule_digest","target_build","mode","evidence_ref"):
            response=c.post(route,json={**payload,extra:"NOT_ECHOED"},headers=headers)
            assert response.status_code==422 and "NOT_ECHOED" not in response.text
        assert c.post(route+"?command=NOT_ECHOED",json=payload,headers=headers).status_code==422
        duplicate=json.dumps(payload)[:-1]+',"role_ref":"NOT_ECHOED"}'
        duplicate_response=c.post(route,content=duplicate,headers={**headers,"Content-Type":"application/json"})
        assert duplicate_response.status_code in (400,422) and "NOT_ECHOED" not in duplicate_response.text
        assert not driver.lab.calls
        for invalid in ({**payload,"role_ref":oid("role")},{**payload,"case_version":2},
                        {**payload,"confirm_isolated_target":False}):
            assert c.post(route,json=invalid,headers=headers).status_code in (409,422)
        wrong_project={**payload,"project_id":oid("project")}
        assert c.post(base(wrong_project),json=wrong_project,headers=headers).status_code==409
        assert c.get(route).json()["runs"]==[]
        began=c.post(route,json=payload,headers=headers)
        assert began.status_code==202,began.text
        initial=began.json()
        assert initial["business_verdict"]=="UNKNOWN" and initial["formal_owner_live"] is False
        assert initial["phase_count"]==7 and initial["captured_phase_count"]==0
        run_url=route+"/"+initial["run_id"]
        assert c.post(route,json=payload,headers=headers).status_code==409
        result=finish(c,run_url)
        assert result["status"]=="COMPLETED_REFERENCE_ONLY",result
        assert result["verified_phase_count"]==7 and result["integrity_status"]=="VERIFIED_SYNTHETIC_REFERENCES"
        assert result["model_calls"]==0 and result["independent_execution_verified"] is False
        assert result["business_verdict"]=="UNKNOWN" and result["mode"]=="SYNTHETIC_REFERENCE_ONLY"
        scores=[p["fixture_comparison"] for p in result["phases"]]
        assert scores==["MATCH","MATCH","MATCH","MISMATCH","MISMATCH","MISMATCH","MATCH"]
        phase=result["phases"][4]
        assert phase["phase"]=="S_OLD_SUCCESS" and phase["actual_dom"]["value"]=="A-110"
        assert phase["expected_fixture_dom"]["value"]=="A-190"
        assert phase["response_fulfillment_order"]==[2,1]
        assert phase["business_verdict"]=="UNKNOWN"
        image=c.get(phase["screenshot"]["url"])
        assert image.status_code==200 and image.headers["content-type"]=="image/png"
        assert image.headers["cache-control"]=="no-store"
        assert sha256(image.content).hexdigest()==phase["screenshot"]["sha256"]==image.headers["x-evidence-sha256"]
        wrong=base(wrong_project)+"/"+result["run_id"]
        assert c.get(wrong).status_code==404
        assert c.post(wrong+"/cancel",json={},headers=headers).status_code==404
        assert c.get(wrong+"/evidence/"+phase["evidence_id"]+"/image").status_code==404
        assert c.get(run_url+"/evidence/"+oid("v6e")+"/image").status_code==404
        assert c.post(run_url+"/cancel",json={"command":"bad"},headers=headers).status_code==422
        assert c.get(route).json()["runs"][0]["run_id"]==result["run_id"]
        # Damage the original proof image: completed lifecycle remains true,
        # but verified evidence is lost and every downstream chain is refused.
        filename=driver.vault.root/(phase["evidence_id"]+".png")
        raw=filename.read_bytes()
        filename.write_bytes(raw[:-1]+bytes([raw[-1]^1]))
        damaged=c.get(run_url).json()
        assert damaged["status"]=="COMPLETED_REFERENCE_ONLY"
        assert damaged["integrity_status"]=="UNVERIFIED_EVIDENCE"
        assert damaged["verified_phase_count"]==4
        assert "screenshot" not in damaged["phases"][4]
        assert c.get(phase["screenshot"]["url"]).status_code==404
        filename.write_bytes(raw)
        assert c.get(run_url).json()["verified_phase_count"]==7
        assert driver._closed and not driver.lab.thread.is_alive()
        assert c.post(run_url+"/cancel",json={},headers=headers).json()["status"]=="COMPLETED_REFERENCE_ONLY"
        assert c.post("/api/v6/auth/logout",json={},headers=headers).status_code==200
        assert c.get(run_url).status_code==401 and c.get(phase["screenshot"]["url"]).status_code==401
    # No silently reconstructed historical authority after service restart.
    with TestClient(mounted(directory),base_url=ORIGIN) as c:
        login(c,action="login")
        assert c.get(run_url).status_code==409
        assert c.get(phase["screenshot"]["url"]).status_code==409
    print("actual TCP HTTP synthetic reference-only:",scores)


@pytest.mark.skipif(not BROWSER,reason="explicit sandbox browser executable required")
def test_http_cancel_and_shutdown(tmp_path):
    directory,driver,d,registration=fixture(tmp_path,variant="fixed")
    runtime=OwnerTaskApiRuntime(d.registry,{registration["registration_id"]:driver},data_directory=directory)
    route=base(d.scope)
    with TestClient(mounted(directory,runtime),base_url=ORIGIN) as c:
        headers=login(c)
        initial=c.post(route,json=d.payload(registration),headers=headers)
        assert initial.status_code==202
        run_url=route+"/"+initial.json()["run_id"]
        # Wait until actual first synthetic receipt is visible before cancelling.
        deadline=time.monotonic()+15
        while time.monotonic()<deadline:
            current=c.get(run_url).json()
            if current["verified_phase_count"]>=1: break
            time.sleep(.02)
        assert current["verified_phase_count"]>=1 and current["status"]=="RUNNING",current
        cancelling=c.post(run_url+"/cancel",json={},headers=headers)
        assert cancelling.status_code==200,cancelling.text
        assert cancelling.json()["status"] in ("CANCELLING","CANCELLED")
        final=finish(c,run_url)
        assert final["status"]=="CANCELLED",final
        assert 1<=final["captured_phase_count"]<7
        assert final["formal_owner_live"] is False and final["business_verdict"]=="UNKNOWN"
        assert driver._closed and not driver.lab.thread.is_alive()
    assert runtime._closed


@pytest.mark.skipif(not BROWSER,reason="explicit sandbox browser executable required")
def test_http_shutdown_interrupts_active_task(tmp_path):
    directory,driver,d,registration=fixture(tmp_path,variant="fixed")
    runtime=OwnerTaskApiRuntime(d.registry,{registration["registration_id"]:driver},data_directory=directory)
    route=base(d.scope)
    with TestClient(mounted(directory,runtime),base_url=ORIGIN) as c:
        headers=login(c)
        response=c.post(route,json=d.payload(registration),headers=headers)
        assert response.status_code==202
        runid=response.json()["run_id"]
    record=runtime._runs[runid]
    assert runtime._closed and record.status=="CANCELLED"
    assert driver._closed and not driver.lab.thread.is_alive()


@pytest.mark.skipif(not BROWSER,reason="explicit sandbox browser executable required")
def test_runtime_prevents_live_and_cross_profile(tmp_path):
    directory,driver,d,registration=fixture(tmp_path,actual_mode="LIVE")
    import asyncio
    try:
        with pytest.raises(TypeError,match="registration not verified"):
            OwnerTaskApiRuntime(d.registry,{registration["registration_id"]:driver},data_directory=directory)
    finally:asyncio.run(driver.aclose())
    other=tmp_path/"second"
    other.mkdir()
    directory,driver,d,registration=fixture(other)
    runtime=OwnerTaskApiRuntime(d.registry,{registration["registration_id"]:driver},data_directory=directory)
    wrong=tmp_path/"other-profile"
    with TestClient(mounted(wrong,runtime),base_url=ORIGIN) as c:
        headers=login(c)
        denied=c.post(base(d.scope),json=d.payload(registration),headers=headers)
        assert denied.status_code==409 and "OWNER_TASK_PROFILE_MISMATCH" in denied.text
        assert not driver.lab.calls
    assert driver._closed


def test_default_blocked_and_demo_forbidden(tmp_path):
    d=Drill()
    registration=d.register()
    payload=d.payload(registration)
    route=base(d.scope)
    with TestClient(mounted(tmp_path/"personal"),base_url=ORIGIN) as c:
        headers=login(c)
        blocked=c.post(route,json=payload,headers=headers)
        assert blocked.status_code==409 and "OWNER_TASK_CONTROLLER_UNAVAILABLE" in blocked.text
        assert c.get(route).status_code==409
    with TestClient(mounted(tmp_path/"demo",auth_mode="demo"),base_url="http://localhost:7861") as c:
        headers=login(c,mode="demo",action="login")
        assert c.post(route,json=payload,headers=headers).status_code==403
        assert c.post(route+"/"+oid("run")+"/cancel",json={},headers=headers).status_code==403


@pytest.mark.skipif(not BROWSER,reason="explicit sandbox browser executable required")
def test_http_pinned_case_revocation_stops_actual_run(tmp_path):
    directory,driver,d,registration=fixture(tmp_path,variant="fixed")
    runtime=OwnerTaskApiRuntime(d.registry,{registration["registration_id"]:driver},data_directory=directory)
    route=base(d.scope)
    with TestClient(mounted(directory,runtime),base_url=ORIGIN) as c:
        headers=login(c)
        initial=c.post(route,json=d.payload(registration),headers=headers)
        assert initial.status_code==202
        run_url=route+"/"+initial.json()["run_id"]
        deadline=time.monotonic()+15
        while time.monotonic()<deadline:
            current=c.get(run_url).json()
            if current["verified_phase_count"]>=1:break
            time.sleep(.02)
        assert current["status"]=="RUNNING" and current["verified_phase_count"]>=1
        withdrawn=c.post("/api/v2/cases/"+d.scope["case_id"]+"/retire",
                         json={"case_version":d.scope["case_version"]},headers=headers)
        assert withdrawn.status_code==200,withdrawn.text
        final=finish(c,run_url)
        assert final["status"]=="BLOCKED" and final["reason_code"]=="OWNER_TASK_SCOPE_CHANGED",final
        assert 1<=final["captured_phase_count"]<7
        assert final["business_verdict"]=="UNKNOWN"
        assert driver._closed and not driver.lab.thread.is_alive()


@pytest.mark.skipif(not BROWSER,reason="explicit sandbox browser executable required")
@pytest.mark.parametrize("auth_mode",["legacy","demo"])
def test_runtime_refuses_unprotected_legacy_even_if_injected(tmp_path,auth_mode):
    native="v6_owner_task_runtime" in inspect.signature(create_app).parameters
    if not native and auth_mode=="demo":
        pytest.skip("native fail-closed startup owns prebuilt driver cleanup")
    directory,driver,d,registration=fixture(tmp_path)
    runtime=OwnerTaskApiRuntime(d.registry,{registration["registration_id"]:driver},data_directory=directory)
    try:
        if native:
            # The integrated app must refuse startup, not merely return a
            # route-level 403 after starting an unprotected controller.
            # The demo candidate uses a separate fresh synthetic directory.
            selected_directory=directory if auth_mode=="legacy" else tmp_path/"demo"
            with pytest.raises(RuntimeError,match="Fixed owner task runtime requires an authenticated personal instance"):
                with TestClient(mounted(selected_directory,runtime,auth_mode=auth_mode),base_url=ORIGIN):
                    pytest.fail("nonpersonal controller unexpectedly started")
        else:
            # Prior isolated standalone harness had no native lifespan hook;
            # preserve its original route-level refusal test.
            with TestClient(mounted(directory,runtime,auth_mode="legacy"),base_url=ORIGIN) as c:
                response=c.post(base(d.scope),json=d.payload(registration))
                assert response.status_code==403 and "OWNER_TASK_AUTH_REQUIRED" in response.text
        assert not driver.lab.calls and not driver.vault._issued
        assert runtime._closed and driver._closed and not driver.lab.thread.is_alive()
    finally:
        # Failure above must still fail. Clean up only our own disposable lab.
        if not driver._closed:
            import asyncio
            asyncio.run(driver.aclose())


@pytest.mark.skipif(not BROWSER,reason="explicit sandbox browser executable required")
def test_native_failed_storage_lock_closes_prebuilt_synthetic_driver(tmp_path):
    if "v6_owner_task_runtime" not in inspect.signature(create_app).parameters:
        pytest.skip("native lifespan startup cleanup required")
    from shipready.data_lock import hold_data_directory,DataDirectoryBusyError
    directory,driver,d,registration=fixture(tmp_path)
    runtime=OwnerTaskApiRuntime(d.registry,{registration["registration_id"]:driver},data_directory=directory)
    try:
        # The real local storage lock is held by this test only. The failing
        # app must not steal it or leak its prebuilt synthetic server.
        with hold_data_directory(directory):
            with pytest.raises(DataDirectoryBusyError):
                with TestClient(mounted(directory,runtime,auth_mode="personal"),base_url=ORIGIN):
                    pytest.fail("locked personal storage unexpectedly started")
            assert not driver.lab.calls and not driver.vault._issued
            assert runtime._closed and driver._closed and not driver.lab.thread.is_alive()
    finally:
        if not driver._closed:
            import asyncio
            asyncio.run(driver.aclose())
