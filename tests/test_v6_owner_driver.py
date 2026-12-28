"""Real browser/HTTP/DB fixture controls; explicitly not owner LIVE."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path

import pytest

from shipready.v6_owner_driver import SyntheticOwnerTaskDriver, DriverRefused, create_private_synthetic_directory
from shipready.v6_owner_registration import OwnerTaskDispatch, OwnerTaskRefused
from test_v6_owner_registration import Drill, oid

BROWSER = os.environ.get("SHIPREADY_CHROMIUM_EXECUTABLE")


def fixture(root, drill, variant):
    create_private_synthetic_directory(root)
    return SyntheticOwnerTaskDriver(root, expected_scope=drill.scope,
                                    expected_aliases=drill.common,
                                    chromium_executable=Path(BROWSER), variant=variant)


@pytest.mark.skipif(not BROWSER, reason="explicit sandbox browser executable required")
@pytest.mark.parametrize("variant", ["fixed", "fault"])
def test_actual_seven_phase_synthetic_reference(tmp_path, variant):
    async def exercise():
        d = Drill()
        driver = fixture(tmp_path / variant, d, variant)
        observed_dispatches = []
        refs = []
        facts = []
        async def actual(dispatch):
            observed_dispatches.append(dispatch)
            return await driver(dispatch)
        d.registry = d.make_registry(driver=actual)
        session = d.begin()
        try:
            for i in range(7):
                row = await session.dispatch_next()
                ref = row["evidence_ref"]
                refs.append(ref)
                dispatch = observed_dispatches[-1]
                kwargs = {"binding": dispatch.binding, "run_id": dispatch.run_id,
                          "phase": dispatch.phase, "phase_index": dispatch.phase_index}
                fact = driver.verify(ref, **kwargs)
                assert fact and fact["formal_owner_live"] is False
                assert fact["independent_execution_verified"] is False
                assert fact["business_verdict"] == "UNKNOWN"
                assert fact["mode"] == "SYNTHETIC_REFERENCE_ONLY"
                assert fact["phase_index"] == i+1
                assert fact["request_order"] == [1,2]
                assert fact["response_fulfillment_order"] == ([1,2] if i<2 else [2,1])
                png = driver.image_bytes(ref, **kwargs)
                assert sha256(png).hexdigest() == fact["screenshot"]["sha256"]
                assert fact["independent_readback"]["read_only"] is True
                facts.append(fact)
                assert driver.verify(ref, **{**kwargs,"run_id":oid("run")}) is None
                assert driver.verify(ref, **{**kwargs,"binding":replace(dispatch.binding,mode="LIVE")}) is None
                assert driver.verify(ref, **{**kwargs,"phase_index":0}) is None
                assert driver.verify({**ref,"evidence_digest":"f"*64},**kwargs) is None
            # Actual delayed old same-ID success/failure and distinct old failure.
            result = [x["fixture_comparison"] for x in facts]
            assert result == (["MATCH"]*7 if variant == "fixed" else
                              ["MATCH","MATCH","MATCH","MISMATCH","MISMATCH","MISMATCH","MATCH"])
            # A byte-damaged prior image invalidates the entire downstream chain.
            image = driver.vault.root / (refs[0]["evidence_id"]+".png")
            raw = image.read_bytes()
            image.write_bytes(raw[:-1] + bytes([raw[-1]^1]))
            assert driver.verify(refs[-1],**kwargs) is None
            assert driver.image_bytes(refs[-1],**kwargs) is None
            image.write_bytes(raw)
            assert driver.verify(refs[-1],**kwargs)
            # A forged JSON file with new digest is not accepted into issuance.
            document = driver.vault.root / (refs[-1]["evidence_id"]+".json")
            raw_doc = document.read_bytes()
            amended = {**json.loads(raw_doc),"fixture_comparison":"MATCH"}
            document.write_text(json.dumps(amended))
            assert driver.verify({**refs[-1],"evidence_digest":sha256(document.read_bytes()).hexdigest()},**kwargs) is None
            assert driver.verify(refs[-1],**kwargs) is None
            document.write_bytes(raw_doc)
            print(variant, [(f["phase"], f["response_fulfillment_order"], f["fixture_comparison"], f["actual_dom"]) for f in facts])
        finally:
            await driver.aclose()
    asyncio.run(exercise())


@pytest.mark.skipif(not BROWSER, reason="explicit sandbox browser executable required")
def test_actual_single_phase_and_refusals(tmp_path):
    async def exercise():
        d = Drill(task_kind="SAME_ID_DELAYED_RESPONSE")
        driver = fixture(tmp_path/"single", d,"fixed")
        seen=[]
        async def actual(dispatch):
            seen.append(dispatch)
            # Reject the otherwise exact LIVE binding *before* the first
            # browser action (not merely because a later run is completed).
            for invalid in (replace(dispatch.binding, mode="LIVE"),
                            replace(dispatch.binding, role_ref=oid("role"))):
                with pytest.raises(DriverRefused,match="V6_DISPATCH_SCOPE_UNVERIFIED"):
                    await driver(replace(dispatch,binding=invalid))
            assert not driver.lab.calls and not driver.vault._issued
            return await driver(dispatch)
        d.registry=d.make_registry(driver=actual)
        session=d.begin()
        try:
            result=await session.dispatch_next()
            dd=seen[-1]
            ref=result["evidence_ref"]
            kwargs={"binding":dd.binding,"run_id":dd.run_id,"phase":dd.phase,"phase_index":dd.phase_index}
            fact=driver.verify(ref,**kwargs)
            assert fact["phase"]=="S_OLD_SUCCESS" and fact["fixture_comparison"]=="MATCH"
            with pytest.raises(DriverRefused):
                await driver(OwnerTaskDispatch(replace(dd.binding,mode="LIVE"),oid("run"),dd.phase,1,lambda: None))
            with pytest.raises(DriverRefused):
                await driver(dd)
            # Reader fails closed for even a zero-byte sidecar.
            sidecar=driver.lab.db.with_name(driver.lab.db.name+"-wal")
            sidecar.touch()
            with pytest.raises(DriverRefused,match="V6_READBACK_SIDECAR_UNSUPPORTED"):
                driver.lab.independent_read("A",2)
            sidecar.unlink()
            assert driver.lab.independent_read("A",2)["value"]=="A-190"
        finally:
            await driver.aclose()
        with pytest.raises(DriverRefused):
            await driver(dd)
    asyncio.run(exercise())


@pytest.mark.skipif(not BROWSER, reason="explicit sandbox browser executable required")
def test_actual_denied_origin_and_pre_action_recheck(tmp_path):
    async def exercise():
        from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
        from threading import Thread
        hits=[]
        class Denied(BaseHTTPRequestHandler):
            def do_GET(self):
                hits.append(True)
                self.send_response(200)
                self.end_headers()
            def log_message(self,*_):pass
        denied=ThreadingHTTPServer(("127.0.0.1",0),Denied)
        thr=Thread(target=denied.serve_forever,daemon=True)
        thr.start()
        d=Drill(task_kind="SAME_ID_DELAYED_RESPONSE")
        driver=fixture(tmp_path/"denied",d,"fixed")
        # Actual forbidden attempt from fixture browser; no external host.
        html=driver.lab.html
        driver.lab.html=lambda:html()+f'<script>fetch("http://127.0.0.1:{denied.server_port}/denied").catch(()=>{{}})</script>'
        d.registry=d.make_registry(driver=driver)
        session=d.begin()
        try:
            with pytest.raises(OwnerTaskRefused,match="OWNER_TASK_DRIVER_FAILED"):await session.dispatch_next()
            assert session.status()["status"] == "BLOCKED"
            assert not hits
            assert not driver.vault._issued
        finally:
            await driver.aclose()
            await asyncio.to_thread(denied.shutdown)
            denied.server_close()
            thr.join(timeout=3)
        d=Drill(task_kind="SAME_ID_DELAYED_RESPONSE")
        driver=fixture(tmp_path/"cancel",d,"fixed")
        async def cancel_before_actual(dispatch):
            d.lease_revoked=True
            return await driver(dispatch)
        d.registry=d.make_registry(driver=cancel_before_actual)
        session=d.begin()
        try:
            with pytest.raises(OwnerTaskRefused,match="OWNER_TASK_DATABASE_LEASE_UNVERIFIED"):await session.dispatch_next()
            assert session.status()["status"] == "BLOCKED"
            assert not driver.lab.calls and not driver.vault._issued
        finally:await driver.aclose()
    asyncio.run(exercise())
