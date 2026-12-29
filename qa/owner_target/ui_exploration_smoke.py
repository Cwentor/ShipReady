"""Actual Chromium V5 exploration UI integration smoke on disposable ShipReady.

Explicit local router registration is allowed only for standalone role02
development copies. Integrated candidates must run without this option.
"""
from __future__ import annotations
import asyncio
import os
from pathlib import Path
import socket
import tempfile
from urllib.parse import urlsplit
from fastapi.testclient import TestClient
from playwright.async_api import async_playwright,expect
import uvicorn
import httpx
import shipready.api as api
from shipready.project_runner import _open_sandboxed_browser
from qa.runtime.harness import MODELS_OFF,req

async def verify():
    os.environ.update({**MODELS_OFF,"SHIPREADY_SOL_ENABLED":"0","SHIPREADY_SOL_AGENT_ENABLED":"0"})
    if "v2_explore" not in api.V2_MODULES:
        if os.getenv("SHIPREADY_ROLE02_STANDALONE")!="1":
            raise RuntimeError("Integrated explorer router missing")
        api.V2_MODULES=(*api.V2_MODULES,"v2_explore")
        api.V2_PREREQUISITES["v2_explore"]=("v2_projects","v2_project_profile","v2_execution")
    with tempfile.TemporaryDirectory(prefix="shipready-explore-ui-") as td:
        directory=Path(td)
        os.environ["SHIPREADY_DATA_DIR"]=str(directory)
        with TestClient(api.create_app(data_dir=directory),base_url="http://127.0.0.1") as c:
            p=req(c,"POST","/projects/import",{"name":"V5 UI synthetic exploration","mode":"static","entry":"index.html",
                "files":[{"path":"index.html","content":
                    '<h1>Fixture</h1><form><input required><button>Submit</button></form>'
                    '<a href="other.html">Other</a><script>throw Error("synthetic");</script>'},
                    {"path":"other.html","content":"<h1>Other</h1>"}]},201)
        sock=socket.socket()
        sock.bind(("127.0.0.1",0));sock.listen(128)
        origin=f"http://127.0.0.1:{sock.getsockname()[1]}"
        server=uvicorn.Server(uvicorn.Config(api.create_app(data_dir=directory),log_level="error",access_log=False))
        task=asyncio.create_task(server.serve(sockets=[sock]))
        while not server.started:
            if task.done():raise RuntimeError("smoke server unavailable")
            await asyncio.sleep(.03)
        errors=[]; calls=[]
        try:
            async with async_playwright() as pw:
                browser=await _open_sandboxed_browser(pw)
                context=await browser.new_context(viewport={"width":1360,"height":960},service_workers="block",offline=True,permissions=[])
                async def gate(route):
                    parsed=urlsplit(route.request.url)
                    if parsed.scheme+"://"+parsed.netloc==origin:
                        calls.append((route.request.method,parsed.path))
                        # The standard sandbox proxy denies all direct sockets.
                        # Mediate only this disposable ShipReady HTTP origin;
                        # preserve sandbox and never use browser proxy bypass.
                        async with httpx.AsyncClient(trust_env=False,follow_redirects=False,timeout=70) as client:
                            reply=await client.request(route.request.method,route.request.url,
                                content=route.request.post_data_buffer,
                                headers={k:v for k,v in route.request.headers.items() if k.lower() in {"accept","content-type","origin","referer"}})
                        if 300<=reply.status_code<400 or len(reply.content)>12*1024*1024:
                            errors.append("invalid loopback response");await route.abort();return
                        await route.fulfill(status=reply.status_code,body=reply.content,
                            content_type=reply.headers.get("content-type","application/octet-stream"))
                    else:errors.append("foreign route denied");await route.abort()
                await context.route("**/*",gate)
                async def ws(socket):await socket.close(code=1008)
                await context.route_web_socket("**/*",ws)
                page=await context.new_page()
                page.on("pageerror",lambda _:errors.append("workbench page error"))
                await page.goto(origin+"/",wait_until="domcontentloaded")
                await page.get_by_role("button",name="升级工作台",exact=True).click()
                project=page.get_by_role("button",name="V5 UI synthetic exploration",exact=False)
                await expect(project).to_be_visible(timeout=15000)
                await project.click()
                panel=page.get_by_test_id("v2-readonly-exploration")
                if not await panel.count():
                    await page.get_by_role("button",name="02 用例与审核",exact=True).click()
                await expect(panel).to_be_visible(timeout=15000)
                await panel.get_by_role("button",name="发现可探索范围").click()
                await expect(panel.get_by_text("可探索 · 静态页面",exact=False)).to_be_visible(timeout=20000)
                await panel.get_by_role("button",name="执行选定快照页只读探索").click()
                await expect(panel.get_by_text("页面运行异常 · /index.html",exact=False)).to_be_visible(timeout=30000)
                await expect(panel.get_by_text("已观察，业务结论未知",exact=True)).to_be_visible()
                await page.set_viewport_size({"width":400,"height":820})
                await expect(panel).to_be_visible()
                assert not errors,errors
                assert sum(method=="POST" and path.endswith("/exploration") for method,path in calls)==1,calls
                assert not any(method=="POST" and ("/runs" in path or "/analysis" in path) for method,path in calls),calls
                await context.close()
                await browser.close()
        finally:
            server.should_exit=True
            await asyncio.wait_for(task,timeout=15)
    print("PASS: actual sandboxed Chromium UI selected revision, scope discovery, read-only exploration, runtime phenomenon, no model/target-run POST. Synthetic fixture only.")

if __name__=="__main__":asyncio.run(verify())
