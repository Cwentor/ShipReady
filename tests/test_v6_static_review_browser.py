"""Actual authenticated local ShipReady UI with public source-only snapshots.

No synthetic API verdicts, target execution, model calls, external requests or
user projects. Tamper/delay controls alter only independent browser delivery.
"""
from __future__ import annotations
import asyncio
import os
from pathlib import Path
import socket
import subprocess
import shutil
from tempfile import TemporaryDirectory
from threading import Thread
import time
import unittest
import httpx
import uvicorn
from playwright.async_api import async_playwright
from shipready.api import create_app
from shipready.project_runner import _open_sandboxed_browser

ROOT=Path(__file__).resolve().parents[1]
OWNER="static.fixture"
PASSWORD="public-synthetic-fixture-2026"
PANEL="""<template>
  <button data-testid="refresh" @click="fetchItem">Refresh</button>
  <p v-if="warning">{{ warning }}</p><p>{{ items }}</p>
</template>
<script setup lang="ts">
import {ref} from 'vue';
import {read} from './transport';
const focus=ref(null);
const items=ref([]);
const warning=ref('');
async function fetchItem(){
 const row=focus.value?.serialCode;
 if(!row)return;
 try {
  const result=await read(row);
  if(focus.value?.serialCode!==row)return;
  items.value=result.items;
 } catch(exc) {
  warning.value=String(exc);
 }
}
function refresh(){void fetchItem();}
function secondary(){fetchItem();}
</script>
"""
FILES=[{"path":"Panel.vue","content":PANEL},{"path":"transport.ts","content":"export async function read(code:string){ const response=await fetch('/service/read?code='+code); return response.json(); }\n"}]
OTHER=[{"path":"control.ts","content":"export function untouched(){ return 7; }\n"}]
CHANGE_LINE=next(i for i,line in enumerate(PANEL.splitlines(),1) if "items.value=result.items" in line)
CHANGE="  items.value=result.items ?? [];"

class ActualStaticReview(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=TemporaryDirectory(prefix="shipready-static-review-")
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.directory=Path(cls.tmp.name)
        # Only build trusted ShipReady source, never imported fixture code.
        command=["npm","run","build"]
        if os.name=="nt":
            node=shutil.which("node.exe"); npm=shutil.which("npm.cmd")
            if not node or not npm: raise RuntimeError("Node.js and npm build tools are required.")
            npm_cli=Path(npm).resolve().parent/"node_modules"/"npm"/"bin"/"npm-cli.js"
            if not npm_cli.is_file(): raise RuntimeError("npm CLI entry not found in the resolved npm installation.")
            command=[node,str(npm_cli),"run","build"]
        build=subprocess.run(command,cwd=ROOT/"frontend",capture_output=True,text=True,timeout=60)
        if build.returncode:raise RuntimeError(build.stdout+build.stderr)
        app=create_app(data_dir=cls.directory,auth_mode="personal")
        sock=socket.socket();sock.bind(("127.0.0.1",0));sock.listen(128)
        port=sock.getsockname()[1];cls.origin=f"http://127.0.0.1:{port}"
        server=uvicorn.Server(uvicorn.Config(app,host="127.0.0.1",port=port,log_level="error",lifespan="on"))
        thread=Thread(target=server.run,kwargs={"sockets":[sock]},daemon=True);thread.start()
        def stop():server.should_exit=True;thread.join(12);sock.close()
        cls.addClassCleanup(stop)
        deadline=time.monotonic()+12
        while not server.started and time.monotonic()<deadline:time.sleep(.1)
        if not server.started:raise RuntimeError("local fixture server failed startup")
        with httpx.Client(base_url=cls.origin,timeout=20,trust_env=False) as c:
            session=c.get("/api/v6/auth/session").json()
            login=c.post("/api/v6/auth/setup",json={"username":OWNER,"password":PASSWORD,"remember":False},
                    headers={"Origin":cls.origin,"X-ShipReady-CSRF":session["csrf_token"]})
            if login.status_code!=200:raise RuntimeError(login.text)
            state=c.get("/api/v6/auth/session").json();headers={"Origin":cls.origin,"X-ShipReady-CSRF":state["csrf_token"]}
            def import_project(name,files):
                r=c.post("/api/v2/projects/import",json={"name":name,"mode":"source","files":files},headers=headers)
                if r.status_code!=201:raise RuntimeError(r.text)
                return r.json()
            cls.project=import_project("Public asynchronous source fixture",FILES)
            cls.control=import_project("Independent unrelated source control",OTHER)
            cls.report=c.get(f"/api/v6/projects/{cls.project['project_id']}/revisions/{cls.project['revision']}/source-review?scope=all").json()
            if len(cls.report.get("findings",[]))<2:raise RuntimeError(str(cls.report))
    async def asyncSetUp(self):
        self.pw=await async_playwright().start();self.addAsyncCleanup(self.pw.stop)
        self.browser=await _open_sandboxed_browser(self.pw);self.addAsyncCleanup(self.browser.close)
        self.ctx=await self.browser.new_context(offline=True,viewport={"width":1366,"height":768},permissions=[],service_workers="block")
        self.addAsyncCleanup(self.ctx.close)
        async def local_only(route):
            if route.request.url.startswith(self.origin+"/"):
                response=await self.fetch_actual(route)
                await self.fulfill_actual(route,response)
            else:await route.abort("blockedbyclient")
        await self.ctx.route("**/*",local_only)
        await self.ctx.route_web_socket("**/*",lambda w:w.close(code=1008))
        self.page=await self.ctx.new_page();self.errors=[]
        self.page.on("pageerror",lambda e:self.errors.append(str(e)))
        await self.page.goto(self.origin+"/",wait_until="domcontentloaded")
        await self.page.locator("#v6-username").fill(OWNER)
        await self.page.locator("#v6-password").fill(PASSWORD)
        await self.page.locator(".v6-login-submit").click()
        try:await self.page.get_by_label("当前项目").wait_for(timeout=8000)
        except Exception as exc:raise AssertionError(await self.page.locator("body").inner_text()) from exc
        await self.page.get_by_label("当前项目").select_option(self.project["project_id"])
        overview=self.page.get_by_test_id("v6-brief")
        await overview.get_by_role("button",name="查看源码与建议").wait_for(timeout=20000)
        self.assertIn("怎么验证",await overview.inner_text())
        self.assertIn("建议怎么改",await overview.inner_text())
        self.assertTrue(await overview.get_by_role("button",name="用 SOL 概括").is_visible())
        await overview.get_by_role("button",name="查看源码与建议").click()
        await self.page.get_by_test_id("v6-static-source").get_by_test_id("v6-code-inspector").locator(".sr6-editor-lines").wait_for(timeout=20000)
    async def fetch_actual(self,route):
        # The production browser deliberately blocks all direct network via its
        # fail-closed proxy. Relay only the authorized *platform* loopback
        # origin to the actual running server, never changing sandbox flags.
        assert route.request.url.startswith(self.origin+"/")
        headers=await route.request.all_headers()
        for key in ("host","connection","content-length","transfer-encoding","accept-encoding"):
            headers.pop(key,None)
        async with httpx.AsyncClient(trust_env=False,follow_redirects=False,timeout=30) as c:
            return await c.request(route.request.method,route.request.url,headers=headers,content=route.request.post_data_buffer)
    async def fulfill_actual(self,route,response,body=None):
        import json
        headers=dict(response.headers)
        for key in ("content-length","transfer-encoding","content-encoding","connection"):
            headers.pop(key,None)
        cookies=response.headers.get_list("set-cookie")
        if len(cookies)>1:
            # Route.fulfill's headers object represents one value per name.
            # Forward the actual non-deletion session cookie; the omitted
            # pre-auth deletion does not grant authorization.
            issued=[c for c in cookies if "Max-Age=0" not in c]
            assert len(issued)==1
            headers["set-cookie"]=issued[0]
        content=response.content if body is None else json.dumps(body,ensure_ascii=False).encode()
        await route.fulfill(status=response.status_code,headers=headers,body=content)

    async def shot(self,name):
        folder=os.environ.get("SHIPREADY_STATIC_UI_ARTIFACTS")
        if folder:
            dest=Path(folder);dest.mkdir(parents=True,exist_ok=True)
            await self.page.evaluate("window.scrollTo(0,0)")
            await self.page.screenshot(path=str(dest/name))
    async def submit_plan(self):
        code=self.page.get_by_test_id("v6-static-source").get_by_test_id("v6-code-inspector")
        await code.get_by_role("button",name=f"选择第{CHANGE_LINE}行（Shift扩展）",exact=True).click()
        await code.get_by_role("button",name="分析修改影响",exact=True).click()
        await code.get_by_label("计划修改代码").fill(CHANGE)
        await code.get_by_role("button",name="分析关联影响",exact=True).click()
    async def test_actual_static_source_plan_diff_graph_no_evidence(self):
        p=self.page;src=p.get_by_test_id("v6-static-source");code=src.get_by_test_id("v6-code-inspector")
        candidates=p.get_by_test_id("v6-static-candidates")
        self.assertIn("静态疑点",await candidates.inner_text())
        self.assertIn("items.value=result.items;",await code.inner_text())
        self.assertIn("尚非已确认故障行",await code.inner_text())
        for pane in (candidates,src,p.get_by_role("complementary",name="静态建议与人工复核")):
            box=await pane.bounding_box()
            self.assertIsNotNone(box);self.assertLess(box["y"],650)
        self.assertTrue(await p.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"))
        await self.shot("static-review-light-1366x768.png")
        await code.get_by_label("搜索当前源码").fill("warning")
        self.assertGreater(await code.locator(".sr6-source-match").count(),0)
        await code.get_by_role("button",name="展开上下文").click()
        await code.locator("[data-source-line='7']").wait_for()
        await candidates.get_by_role("button",name="查看全部",exact=False).click()
        items=candidates.get_by_role("button",name="旧请求的错误",exact=False)
        await items.first.click()
        await code.locator(".sr6-editor-lines").wait_for()
        await self.submit_plan()
        right=p.get_by_role("complementary",name="静态建议与人工复核")
        await right.get_by_role("heading",name="计划修改 · 静态影响预览").wait_for(timeout=20000)
        self.assertEqual(await right.get_by_test_id("v6-inline-diff").locator("[data-kind=remove]").count(),1)
        self.assertIn(CHANGE.strip(),await right.get_by_test_id("v6-inline-diff").inner_text())
        await right.get_by_role("button",name="关系图",exact=True).click()
        await right.get_by_role("button",name="放大关系图").click()
        self.assertIn("110%",await right.inner_text())
        await self.shot("static-review-plan-impact-1366x768.png")
        nodes=right.locator(".sr6-graph-node")
        if await nodes.count():
            await nodes.first.click()
            await code.locator(".sr6-editor-lines").wait_for(timeout=10000)
            self.assertIn("fetchItem",await code.inner_text())
        await right.get_by_role("tab",name="测试证据").click()
        self.assertIn("尚无实测截图",await right.get_by_test_id("static-no-screenshot").inner_text())
        self.assertEqual(await right.locator("img").count(),0)
        await right.get_by_role("tab",name="修改建议").click()
        await p.get_by_label("外观").select_option("dark")
        self.assertTrue(await p.locator(".v6-root").evaluate_all("(nodes)=>nodes.length>0&&nodes.every(n=>n.dataset.theme==='dark')"))
        await self.shot("static-review-dark-1366x768.png")
        self.assertFalse(self.errors)
    async def test_actual_wrong_scope_digest_and_delayed_preview_refusal(self):
        p=self.page;src=p.get_by_test_id("v6-static-source");code=src.get_by_test_id("v6-code-inspector")
        # Modify only the returned scope of an actual service response. The
        # frontend must refuse it instead of showing the real-but-wrong report.
        async def wrong_scope(route):
            response=await self.fetch_actual(route);body=response.json();body["scope"]="file:unrelated.ts";await self.fulfill_actual(route,response,body)
        pattern="**/source-review?*"
        await p.route(pattern,wrong_scope)
        await p.get_by_test_id("v6-static-candidates").get_by_role("button",name="重新读取静态范围").click()
        await p.get_by_test_id("v6-static-candidates").get_by_role("alert").wait_for()
        self.assertEqual(await src.get_by_test_id("v6-code-inspector").count(),0)
        await p.unroute(pattern,wrong_scope)
        # A response with forged file body but unchanged hash header must never
        # become editable source or enable plan submission.
        async def wrong_bytes(route):
            response=await self.fetch_actual(route);body=response.json();body["content"]=body["content"].replace("serialCode","changed")
            await self.fulfill_actual(route,response,body)
        source_pattern="**/source?path=*"
        await p.route(source_pattern,wrong_bytes)
        await p.get_by_test_id("v6-static-candidates").get_by_role("button",name="重新读取静态范围").click()
        await code.get_by_role("alert").wait_for()
        self.assertIn("摘要不一致",await code.inner_text())
        self.assertEqual(await code.locator(".sr6-editor-lines").count(),0)
        await p.unroute(source_pattern,wrong_bytes)
        await p.get_by_test_id("v6-static-candidates").get_by_role("button",name="重新读取静态范围").click()
        await code.locator(".sr6-editor-lines").wait_for()
        started=asyncio.Event();release=asyncio.Event()
        async def delayed(route):
            response=await self.fetch_actual(route);started.set();await release.wait()
            await self.fulfill_actual(route,response)
        pattern="**/impact-preview"
        await p.route(pattern,delayed)
        await self.submit_plan()
        await asyncio.wait_for(started.wait(),20)
        try:
            await p.get_by_label("当前项目").select_option(self.control["project_id"])
            await p.get_by_test_id("v6-brief").get_by_role("button",name="查看检查范围与限制").click()
            await p.get_by_test_id("v6-static-candidates").get_by_text("当前范围没有可列静态候选",exact=False).wait_for()
        finally:release.set()
        await p.wait_for_timeout(400)
        self.assertNotIn("items.value=result.items",await p.locator("body").inner_text())
        self.assertEqual(await p.get_by_role("heading",name="计划修改 · 静态影响预览").count(),0)
        self.assertFalse(self.errors)
