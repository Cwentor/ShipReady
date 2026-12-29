"""Actual Chromium + actual local ShipReady synthetic A/B runs.
Test-only harness mounts real viewer into a loopback application, never user data.
Run from repo root with explicit sandbox Chromium and Node deps.
"""
from __future__ import annotations
from contextlib import contextmanager
from hashlib import sha256
import json,os,socket,subprocess,tempfile,threading,time
from pathlib import Path
from urllib.parse import urlsplit
from starlette.routing import Mount
from starlette.staticfiles import StaticFiles
from playwright.sync_api import expect,sync_playwright
import httpx,uvicorn

ROOT=Path(__file__).resolve().parents[2]
OUT=Path(os.environ.get("SHIPREADY_UI_EVIDENCE_DIR",ROOT/"qa-evidence-viewer"))
@contextmanager
def server(app):
    sock=socket.socket();sock.bind(("127.0.0.1",0));sock.listen(128)
    host=f"http://127.0.0.1:{sock.getsockname()[1]}"
    svc=uvicorn.Server(uvicorn.Config(app,log_level="warning",timeout_graceful_shutdown=3))
    thread=threading.Thread(target=svc.run,kwargs={"sockets":[sock]},daemon=True);thread.start()
    try:
        with httpx.Client(trust_env=False,timeout=2) as c:
            end=time.monotonic()+15
            while True:
                try:
                    if c.get(host+"/api/v2/health").status_code==200:break
                except httpx.HTTPError:pass
                if time.monotonic()>end:raise RuntimeError("disposable server did not start")
                time.sleep(.08)
        yield host
    finally:
        svc.should_exit=True;thread.join(8)
        if thread.is_alive():raise RuntimeError("disposable server did not stop")
        sock.close()

def main():
    from shipready.api import create_app
    OUT.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="v6-evidence-real-fixture-") as d:
        temp=Path(d);build=temp/"build";data=temp/"data";data.mkdir()
        # Vite entry is the actual component; use same local installed Vue and
        # a test-only output root; never overwrite product dist.
        code="""import {build} from 'vite';import path from 'node:path';
await build({root:process.cwd(),base:'/role04-fixture/',build:{outDir:process.argv[1],emptyOutDir:false,rollupOptions:{input:path.resolve('qa/v6-evidence-harness.html')}}});"""
        subprocess.run(["node","--input-type=module","-e",code,str(build)],cwd=ROOT/"frontend",check=True)
        app=create_app(data_dir=data,auth_mode="legacy")
        app.router.routes.insert(0,Mount("/role04-fixture",app=StaticFiles(directory=build)))
        with server(app) as host,httpx.Client(trust_env=False,timeout=6) as http:
            def req(method,path,body=None,code=200):
                r=http.request(method,host+"/api/v2"+path,**({"json":body} if body is not None else {}))
                assert r.status_code==code,(path,r.status_code,r.text[:400]);return r.json()
            def files(n):return [{"path":"index.html","content":f'<!doctype html><meta charset="utf-8"><main style="font:28px system-ui;padding:40px"><h1>独立合成金额核对</h1><output data-testid="answer">{n}</output></main>'}]
            a=req("POST","/projects/import",{"name":"Role04 synthetic evidence proof","mode":"static","files":files(3)},201)
            b=req("POST",f"/projects/{a['project_id']}/revisions",{"parent_revision":a["revision"],"mode":"static","files":files(4)},201)
            case=req("POST","/cases",{"project_id":a["project_id"],"title":"Synthetic amount","requirement_refs":["Independent fixture criterion"],"oracle_source":"Expected four; fixed before running", "steps":[{"action":"open"}],"assertions":[{"kind":"text","target":{"test_id":"answer"},"expected":"4"}]},201)
            case=req("POST",f"/cases/{case['case_id']}/approve",{})
            def execute(project,want):
                r=req("POST","/runs",{"project_id":project["project_id"],"revision":project["revision"],"case_ids":[case["case_id"]],"case_versions":{case["case_id"]:case["case_version"]}},202)
                end=time.monotonic()+45
                while time.monotonic()<end:
                    r=req("GET","/runs/"+r["run_id"])
                    if r["status"] not in {"QUEUED","RUNNING"}:break
                    time.sleep(.05)
                assert r["functional_status"]==want,r["status"]
                return r
            left,right=execute(a,"FAIL"),execute(b,"PASS")
            cardset=req("GET",f"/runs/{left['run_id']}/problem-cards?retest_run_id={right['run_id']}")
            card=next(x for x in cardset["cards"] if x["actual"]=="3")
            assert card["observed_comparison"]["status"]=="VERIFIED_BEHAVIOR_COMPARISON"
            proof=[e for e in left["evidence"] if e["kind"]=="screenshot" and e["assertion_id"]==card["assertion_id"]]
            assert len(proof)==1 and proof[0]["available"] is True
            proof=proof[0]
            original=http.get(host+f"/api/v2/runs/{left['run_id']}/evidence/{proof['evidence_id']}").content
            assert sha256(original).hexdigest()==proof["sha256"]
            unexpected=[];errors=[]
            with sync_playwright() as pw:
                browser=pw.chromium.launch(executable_path=os.environ["SHIPREADY_CHROMIUM_EXECUTABLE"],chromium_sandbox=True,args=["--disable-dev-shm-usage"])
                context=browser.new_context(viewport={"width":1000,"height":950},service_workers="block")
                def gate(route):
                    if urlsplit(route.request.url).netloc==urlsplit(host).netloc and urlsplit(route.request.url).scheme=="http":route.continue_()
                    else:unexpected.append("foreign route");route.abort()
                context.route("**/*",gate);context.route_web_socket("**/*",lambda s:s.close(code=1008,reason="QA HTTP only"))
                page=context.new_page();page.on("pageerror",lambda e:errors.append(str(e)))
                try:
                    page.goto(host+f"/role04-fixture/qa/v6-evidence-harness.html?run={left['run_id']}&compare={right['run_id']}")
                    area=page.get_by_role("region",name="测试证据")
                    expect(area.locator(".sr-evidence-thumb img").first).to_be_visible(timeout=12000)
                    expect(area.locator(".sr-evidence-compare img")).to_have_count(2,timeout=12000)
                    page.wait_for_function("Array.from(document.querySelectorAll('.sr-evidence-compare img')).every(x=>x.naturalWidth>0)")
                    expect(area.get_by_text("合成演示 · 实际执行（不是用户真实项目）")).to_be_visible()
                    expect(area.get_by_text("本问题尚无可核验的独立回读，数据库结果保持未知。")).to_be_visible()
                    area.get_by_role("button",name="放大原始问题截图").first.click()
                    dialog=page.get_by_role("dialog",name="原始证据截图")
                    expect(dialog).to_be_visible()
                    dialog.get_by_role("button",name="人工标注区域").click()
                    frame=dialog.locator(".sr-evidence-image-frame");box=frame.bounding_box()
                    page.mouse.move(box["x"]+box["width"]*.1,box["y"]+box["height"]*.1);page.mouse.down()
                    page.mouse.move(box["x"]+box["width"]*.3,box["y"]+box["height"]*.3,steps=8);page.mouse.up()
                    expect(dialog.locator(".sr-evidence-mark")).to_have_count(1)
                    page.screenshot(path=OUT/"V6-role04-actual-screenshot-mark.png")
                    assert http.get(host+f"/api/v2/runs/{left['run_id']}/evidence/{proof['evidence_id']}").content==original
                    page.keyboard.press("Escape");expect(dialog).not_to_be_visible()
                    page.screenshot(path=OUT/"V6-role04-actual-evidence-comparison.png",full_page=True)
                    # Scope clearing revokes old object URLs, no stale visual proof.
                    page.get_by_role("button",name="清除选择（QA）").click()
                    expect(area.locator("img")).to_have_count(0)
                    assert not unexpected and not errors,(unexpected,errors)
                finally:context.close();browser.close()
            (OUT/"result.json").write_text(json.dumps({"origin":"SYNTHETIC_PUBLIC_FIXTURE_REAL_RUN","checks":["real FAIL/PASS same-case run","backend same-rule observed comparison","actual two verified PNGs","manual overlay does not modify source bytes","scope selection clears images","zero outside requests and JS errors"],"source_sha256":proof["sha256"],"before_run":left["run_id"],"after_run":right["run_id"],"actual_owner_live":False,"screenshot_count":2},indent=2))
            print("V6 viewer actual synthetic browser evidence PASS, no owner LIVE")
if __name__=="__main__":main()
