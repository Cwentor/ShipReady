"""Actual local HTTP synthetic v2 cancel->immediate app-lifespan exit probe.

Only descendants of this test Python process are inspected via procfs. No
external process is signalled or touched. Run from exact candidate checkout.
Use --hold-cleanup for a deterministic controlled slow browser cleanup, in
addition to natural timing.
"""
from __future__ import annotations
import argparse
import asyncio
import gc
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import json
import os
from pathlib import Path
from threading import Event, Thread
import tempfile
import time

from fastapi.testclient import TestClient

from shipready.api import create_app
from shipready import v2_runs,v2_execution
from shipready.v2_common import request_scope


def pinfo(pid):
    try:
        raw=(Path("/proc")/str(pid)/"stat").read_text()
        tail=raw[raw.rfind(")")+2:].split()
        return {"pid":pid,"state":tail[0],"ppid":int(tail[1]),"start":tail[19]}
    except (OSError,ValueError,IndexError):
        return None


def descendants(pid):
    # This kernel omits /proc/.../children. Read only process stat PPID and
    # creation identity to select our own ancestry; no argv/environment data.
    # No metadata of unrelated processes is emitted, logged or retained.
    table={}
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            item=pinfo(int(entry.name))
            if item:table.setdefault(item["ppid"],[]).append(item)
    result={}
    queue=[pid]
    while queue:
        current=queue.pop()
        for item in table.get(current,[]):
            child=item["pid"]
            if child not in result:
                result[child]=item
                queue.append(child)
    return result


def exercise(hold_cleanup=False, repeat_cancel=False):
    reached=Event()
    cleanup_entered=Event()
    cleanup_finished=Event()
    real_open=v2_execution._open_sandboxed_browser
    if hold_cleanup:
        async def open_observed(pw):
            browser=await real_open(pw)
            real_new_context=browser.new_context
            async def new_context(*args,**kwargs):
                context=await real_new_context(*args,**kwargs)
                real_close=context.close
                async def close_observed(*a,**kw):
                    cleanup_entered.set()
                    # A deterministic bounded wait emulates a temporarily slow
                    # cleanup. Original real close always used if not cancelled.
                    await asyncio.sleep(.35)
                    await real_close(*a,**kw)
                    cleanup_finished.set()
                context.close=close_observed
                return context
            browser.new_context=new_context
            return browser
        v2_execution._open_sandboxed_browser=open_observed
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*_):pass
        def do_GET(self):
            if self.path!="/qa":
                self.send_error(404);return
            raw=b"<!doctype html><main><output data-testid='present'>OK</output></main>"
            self.send_response(200);self.send_header("Content-Type","text/html;charset=utf-8")
            self.send_header("Content-Length",str(len(raw)));self.end_headers();self.wfile.write(raw);reached.set()
    server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
    worker=Thread(target=server.serve_forever,daemon=True);worker.start()
    before=descendants(os.getpid())
    out={}
    try:
        with tempfile.TemporaryDirectory(prefix="shipready-cancel-probe-") as directory:
            root=Path(directory)
            with TestClient(create_app(data_dir=root)) as c:
                p=c.post("/api/v2/projects/import",json={"name":"Isolated synthetic cancellation","mode":"service",
                        "service":{"base_url":f"http://127.0.0.1:{server.server_port}","path_prefix":"/qa",
                                   "authorized":True,"allowed_methods":["GET"]}})
                assert p.status_code in (200,201),p.text
                project=p.json()
                ca=c.post("/api/v2/cases",json={"project_id":project["project_id"],"title":"Synthetic wait for nonexistent control",
                          "requirement_refs":["R-CANCEL"],"preconditions":[],"steps":[{"action":"open"},
                          {"action":"wait","target":{"test_id":"not-present"},"timeout_ms":5000}],
                          "assertions":[{"kind":"text","target":{"test_id":"present"},"expected":"OK"}],
                          "oracle_source":"Synthetic approved independent expectation OK"})
                assert ca.status_code==201,ca.text
                case=ca.json()
                approved=c.post(f"/api/v2/cases/{case['case_id']}/approve",json={})
                assert approved.status_code==200,approved.text
                run=c.post("/api/v2/runs",json={"project_id":project["project_id"],"revision":project["revision"],
                           "case_ids":[case["case_id"]],"case_versions":{case["case_id"]:case["case_version"]}})
                assert run.status_code==202,run.text
                rid=run.json()["run_id"]
                assert reached.wait(15),"real Chromium did not request authorized loopback service"
                # Main request was actually dispatched; no simulated browser.
                actual={k:v for k,v in descendants(os.getpid()).items() if k not in before}
                assert actual,"no owned browser subprocess observed"
                task=v2_runs._TASKS[(root.resolve(),rid)]
                cancelled=c.post(f"/api/v2/runs/{rid}/cancel",json={})
                assert cancelled.status_code==200 and cancelled.json()["status"]=="CANCELLED",cancelled.text
                out={"actual_request":True,"observed_owned_process_count":len(actual),
                     "cancel_count_after_http":task.cancelling(),"repeat_cancel":repeat_cancel,
                     "controlled_slow_cleanup":hold_cleanup}
                if hold_cleanup:assert cleanup_entered.wait(2),"real browser context close not entered"
                if repeat_cancel:
                    repeated=c.post(f"/api/v2/runs/{rid}/cancel",json={})
                    assert repeated.status_code==200 and repeated.json()["status"]=="CANCELLED"
                # Immediately leave actual create_app lifespan; no waiting for
                # browser task or cancellation to settle.
            out.update(cancel_count_after_shutdown=task.cancelling(),task_done=task.done(),
                       cleanup_entered=cleanup_entered.is_set(),cleanup_finished=cleanup_finished.is_set())
            with request_scope(root):
                record=v2_runs.get_run(rid)
                assert record["status"]=="CANCELLED",record
                out["stored_status"]=record["status"]
                out["trace_receipts"]=len([e for e in record["evidence"] if e.get("kind")=="runtime_trace"])
            gc.collect()
            time.sleep(.25)
            owned=[]
            for pid,entry in actual.items():
                now=pinfo(pid)
                if now and now["start"]==entry["start"]:
                    owned.append(now)
            out["owned_processes_alive"]=[x for x in owned if x["state"]!="Z"]
            out["owned_processes_zombie"]=[x for x in owned if x["state"]=="Z"]
            return out
    finally:
        v2_execution._open_sandboxed_browser=real_open
        server.shutdown();server.server_close();worker.join(timeout=2)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--iterations",type=int,default=3)
    parser.add_argument("--hold-cleanup",action="store_true")
    parser.add_argument("--repeat-cancel",action="store_true")
    args=parser.parse_args()
    assert os.environ.get("SHIPREADY_CHROMIUM_EXECUTABLE")
    assert os.name=="posix" and Path("/proc/self/stat").exists()
    for i in range(args.iterations):
        result=exercise(args.hold_cleanup,args.repeat_cancel)
        print(json.dumps({"iteration":i+1,**result},sort_keys=True),flush=True)

if __name__=="__main__":main()
