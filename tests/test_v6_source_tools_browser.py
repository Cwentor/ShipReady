"""Real sandboxed Chromium, offline compiled public fixtures; no target execution."""
from __future__ import annotations
import json
import hashlib
import mimetypes
from pathlib import Path
from tempfile import TemporaryDirectory
import subprocess
import unittest
from playwright.async_api import async_playwright
from shipready.project_runner import _open_sandboxed_browser, _PERMISSIONS
from shipready.v2_execution import _CSP

ROOT=Path(__file__).resolve().parents[1]/"frontend"
ORIGIN="http://127.0.0.1:41879"
BEFORE="const amount = 3000;"
DANGEROUS="<img src=x onerror=alert(1)>"
def detail(name,ref,symbol,lines):
    before="\n".join(lines)
    return {"path":name,"ref_id":ref,"symbol":symbol,"revision":"rev-1","start_line":4,"end_line":3+len(lines),
            "snippet":before,"snippet_hash":hashlib.sha256(before.encode()).hexdigest(),"lines":[{"line":4+i,"text":s} for i,s in enumerate(lines)]}
A=detail("src/config.ts","source-a","config",[BEFORE,DANGEROUS,"const sample = 7;"])
B=detail("src/other.ts","source-b","other",["const other = 100;"])
PATH={"id":"public-path","changed_object":{"ref_id":"source-a","path":"src/config.ts","symbol":"config","name":"amount","line":4},
      "relation":{"kind":"configuration_read_candidate","relationship":"direct","steps":[{"edge_id":"edge1","kind":"configuration_read_candidate","usage":{"ref_id":"source-b","path":"src/other.ts","symbol":"other","line":4}}]},
      "usage":{"ref_id":"source-b","path":"src/other.ts","symbol":"other","line":4},"behavior":{"kind":"page_action","target_id":"action:click:try","description":"静态使用候选"},
      "regression_case_versions":{"public-test":2},"basis":"pinned_static_dependency","confidence":"direct_static_candidate",
      "candidate_only":True,"runtime_execution_confirmed":False}
APP="""<template>
 <div class="v6-root" :data-theme="theme">
  <button id="load-a" @click="loadA">A</button><button id="load-b" @click="loadB">B</button>
  <button id="scope-only" @click="scope='changed-scope'">switch scope</button><button id="scope-fresh" @click="fresh">fresh scope</button>
  <button id="theme" @click="theme='dark'">dark</button>
  <pre id="event">{{JSON.stringify(event)}}</pre>
  <div style="display:grid;grid-template-columns: minmax(0,3fr) minmax(0,2fr);gap:16px">
  <V6CodeInspector :detail="current" :context="context" :scope-key="scope" :highlight-lines="[4]" :suggestion="suggestion"
      @open-source="event=$event" @request-context="openContext" @analyze-impact="event=$event"/>
  <V6ImpactGraph :paths="paths" :scope-key="scope" @open-source="event=$event"/>
  </div>
 </div>
 </template>
 <script setup>
 import {ref} from 'vue'
 import V6CodeInspector from '../src/V6CodeInspector.vue'
 import V6ImpactGraph from '../src/V6ImpactGraph.vue'
 import '../src/v6Style.css'
 const A=__A__,B=__B__,P=__P__
 const scope=ref('project:rev:run:problem'),current=ref(A),context=ref(),event=ref(null),theme=ref('light'),paths=ref([P])
 const suggestion=ref({before:A.lines[0].text,after:'const amount = 10000;',label:'局部建议'})
 const loadA=()=>{current.value=A;context.value=undefined}
 const loadB=()=>{current.value=B;context.value=undefined}
 const fresh=()=>{scope.value='fresh-scope';current.value={...B};paths.value=[{...P,id:'new-path',confidence:'ambiguous_static_candidate'}]}
 function openContext(request){event.value=request;context.value={ref_id:current.value.ref_id,path:current.value.path,revision:current.value.revision,source_file_sha256:'a'.repeat(64),lines:[{line:3,text:'// preceding'},...current.value.lines,{line:current.value.end_line+1,text:'// following'}]}}
 </script>""".replace("__A__",json.dumps(A)).replace("__B__",json.dumps(B)).replace("__P__",json.dumps(PATH,ensure_ascii=False))


class BrowserSourceTools(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=TemporaryDirectory(prefix=".sr6-ui-fixture-",dir=ROOT)
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.base=Path(cls.tmp.name)
        (cls.base/"App.vue").write_text(APP,encoding="utf-8")
        (cls.base/"index.html").write_text('<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"/></head><body style="margin:12px"><div id="app"></div><script type="module" src="/main.js"></script></body></html>')
        (cls.base/"main.js").write_text("import {createApp} from 'vue'; import App from './App.vue'; createApp(App).mount('#app');")
        (cls.base/"vite.config.mjs").write_text("import vue from '@vitejs/plugin-vue'; export default {plugins:[vue()]};")
        # Compiles only platform-owned components and public fixture text.
        build=subprocess.run(["node",str(ROOT/"node_modules/vite/bin/vite.js"),"build",str(cls.base),
                              "--config",str(cls.base/"vite.config.mjs")],cwd=ROOT,capture_output=True,text=True,timeout=40)
        if build.returncode:raise RuntimeError(build.stdout+build.stderr)
    async def asyncSetUp(self):
        pw=await async_playwright().start();self.addAsyncCleanup(pw.stop)
        browser=await _open_sandboxed_browser(pw);self.addAsyncCleanup(browser.close)
        ctx=await browser.new_context(offline=True,permissions=[],service_workers="block",viewport={"width":1366,"height":768})
        self.addAsyncCleanup(ctx.close)
        async def route(r):
            from urllib.parse import urlsplit
            url=urlsplit(r.request.url)
            if url.scheme+"://"+url.netloc!=ORIGIN:return await r.abort("blockedbyclient")
            path=(self.base/"dist"/(url.path.lstrip("/") or "index.html")).resolve()
            if not path.is_relative_to(self.base/"dist") or not path.is_file():return await r.abort("blockedbyclient")
            mime=mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            await r.fulfill(status=200,body=path.read_bytes(),content_type=mime,
                headers={"Content-Security-Policy":_CSP,"Permissions-Policy":_PERMISSIONS})
        await ctx.route("**/*",route)
        await ctx.route_web_socket("**/*",lambda w:w.close(code=1008))
        self.p=await ctx.new_page()
        self.errors=[];self.dialogs=[]
        self.p.on("pageerror",lambda error:self.errors.append(str(error)))
        self.p.on("dialog",lambda d:self.dialogs.append(d.message))
        await self.p.goto(ORIGIN+"/",wait_until="domcontentloaded")
        await self.p.get_by_test_id("v6-code-inspector").wait_for()
    async def test_source_search_context_diff_and_plan_hash(self):
        p=self.p;code=p.get_by_test_id("v6-code-inspector")
        self.assertIn(DANGEROUS,await code.inner_text())
        self.assertEqual(await code.locator("img").count(),0);self.assertFalse(self.dialogs)
        diff=code.get_by_test_id("v6-inline-diff")
        self.assertEqual(await diff.locator("[data-kind=remove]").count(),1)
        self.assertEqual(await diff.locator("[data-kind=add]").count(),1)
        await code.get_by_label("搜索当前源码").fill("sample")
        self.assertEqual(await code.locator(".sr6-source-match").count(),1)
        await code.get_by_role("button",name="展开上下文").click()
        self.assertIn("// preceding",await code.inner_text())
        await code.get_by_role("button",name="选择第4行（Shift扩展）",exact=True).click()
        await code.get_by_role("button",name="分析修改影响",exact=True).click()
        await code.get_by_label("计划修改代码").fill("const amount = 9999;")
        await code.get_by_role("button",name="分析关联影响",exact=True).click()
        event=p.locator("#event")
        await p.wait_for_function("document.querySelector('#event').textContent.includes('9999')")
        data=json.loads(await event.inner_text())
        self.assertEqual(data["before"],BEFORE);self.assertEqual(data["snippet_hash"],hashlib.sha256(BEFORE.encode()).hexdigest())
        self.assertEqual(data["start_line"],4);self.assertEqual(data["ref_id"],"source-a")
        self.assertFalse(self.errors)
    async def test_scope_tabs_graph_zoom_and_stale_refusal(self):
        p=self.p;code=p.get_by_test_id("v6-code-inspector");graph=p.get_by_test_id("v6-impact-graph")
        await p.locator("#load-b").click()
        self.assertEqual(await code.get_by_role("tab").count(),2)
        self.assertIn("const other = 100;",await code.inner_text())
        self.assertEqual(await code.get_by_test_id("v6-inline-diff").count(),0)
        await code.get_by_role("tab",name="config.ts",exact=False).click()
        self.assertIn(BEFORE,await code.inner_text())
        await graph.get_by_role("button",name="关系图",exact=True).click()
        await graph.get_by_role("button",name="放大关系图").click()
        self.assertIn("110%",await graph.inner_text())
        await graph.get_by_role("button",name="直接静态依赖",exact=False).first.click()
        await graph.get_by_role("button",name="other",exact=False).first.click()
        self.assertIn("source-b",await p.locator("#event").inner_text())
        await p.locator("#theme").click()
        self.assertEqual(await p.locator(".v6-root").get_attribute("data-theme"),"dark")
        await p.locator("#scope-only").click()
        self.assertEqual(await code.get_by_role("tab").count(),0)
        self.assertNotIn(BEFORE,await code.inner_text())
        self.assertNotIn("action:click:try",await graph.inner_text())
        await p.locator("#scope-fresh").click()
        self.assertIn("const other = 100;",await code.inner_text())
        self.assertIn("待验证的推测",await graph.inner_text())
        self.assertFalse(self.errors)
