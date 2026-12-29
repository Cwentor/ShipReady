"""Actual sandboxed Chromium, synthetic offline interceptor only (not AutoTest)."""
from __future__ import annotations
import unittest
from playwright.async_api import async_playwright
from shipready.project_runner import _open_sandboxed_browser,_PERMISSIONS
from shipready.v2_execution import _CSP
from shipready.owner_journey import BrowserJourneyObserver
from qa.owner_target.autotest_run_headers import AsyncRunHeaderWindow

ORIGIN="http://127.0.0.1:41321"
PATH="/api/v1/runs"
ROLE="role_"+"a"*32
SECOND="role_"+"b"*32
SCOPE={"project_id":"project_demo","revision":"rev_demo","run_id":"run_demo","case_id":"case_demo",
       "case_version":1,"rule_digest":"1"*64,"plan_digest":"2"*64,"target_build":"3"*64}

HTML="""<!doctype html><input id="plain">
<button id="ordinary" type="button">Create</button>
<button id="keyed" type="button">Keyed</button>
<form action="/api/v1/runs" method="post"><input name="x" value="fixture-private">
<button id="native" type="submit">Native</button></form>
<p id="record">run-synthetic-01</p>
<script>
const button=document.querySelector('#ordinary');
button.addEventListener('click',()=>fetch('/api/v1/runs',{method:'POST',body:'fixture-private'}));
document.querySelector('#keyed').addEventListener('click',()=>fetch('/api/v1/runs',{method:'POST',headers:{'Idempotency-Key':'fixture-private-opaque-key'},body:'fixture-private'}));
</script>"""

class ActualBrowserJourney(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.pw=await async_playwright().start()
        self.addAsyncCleanup(self.pw.stop)
        self.browser=await _open_sandboxed_browser(self.pw)
        self.addAsyncCleanup(self.browser.close)
        self.observed=[]
    async def page(self):
        ctx=await self.browser.new_context(offline=True,permissions=[],service_workers="block")
        self.addAsyncCleanup(ctx.close)
        async def route(r):
            request=r.request
            if request.url==ORIGIN+"/":
                await r.fulfill(status=200,content_type="text/html",body=HTML,headers={
                    "Content-Security-Policy":_CSP,"Permissions-Policy":_PERMISSIONS})
            elif request.url==ORIGIN+PATH and request.method=="POST":
                self.observed.append(request.resource_type)
                await r.fulfill(status=201,content_type="application/json",body='{"id":"run-synthetic-01"}')
            else:await r.abort("blockedbyclient")
        async def ws(w):await w.close(code=1008)
        await ctx.route("**/*",route)
        await ctx.route_web_socket("**/*",ws)
        p=await ctx.new_page()
        await p.goto(ORIGIN+"/",wait_until="domcontentloaded")
        return p

    async def test_real_click_enter_native_and_header_absence(self):
        p=await self.page()
        ob=BrowserJourneyObserver(SCOPE,ORIGIN)
        kwargs={"role_ref":ROLE,"method":"POST","path":PATH}
        async with AsyncRunHeaderWindow(p,ORIGIN) as window:
            click=await ob.observe_ui(p,phase="ordinary_create",gesture_kind="CLICK",
                locator=p.locator("#ordinary"),logical_id_locator=p.locator("#record"),**kwargs)
        self.assertEqual(window.result(),("OBSERVED",("ABSENT",)))
        self.assertEqual(click["observation_status"],"OBSERVED",click)
        self.assertEqual(click["request_count"],1)
        self.assertEqual(click["requests"][0]["resource_type"],"fetch")
        self.assertFalse(click["independently_verified"])
        self.assertEqual(click["business_verdict"],"UNKNOWN")
        self.assertNotIn("run-synthetic-01",str(click))
        async with AsyncRunHeaderWindow(p,ORIGIN) as window:
            focused=await ob.observe_ui(p,phase="new_intent",gesture_kind="FOCUSED_BUTTON_ENTER",
                locator=p.locator("#ordinary"),causal_after=click["observation_id"],**kwargs)
        self.assertEqual(window.result(),("OBSERVED",("ABSENT",)))
        self.assertEqual(focused["request_count"],1)
        self.assertNotEqual(click["operation_id"],focused["operation_id"])
        self.assertNotEqual(click["requests"][0]["request_id"],focused["requests"][0]["request_id"])
        async with AsyncRunHeaderWindow(p,ORIGIN) as window:
            input_enter=await ob.observe_ui(p,phase="repeat_intent",gesture_kind="INPUT_ENTER",
                locator=p.locator("#plain"),causal_after=focused["observation_id"],**kwargs)
        self.assertEqual(window.result(),("NO_MATCH",()))
        self.assertEqual(input_enter["observation_status"],"NO_MATCH")
        async with AsyncRunHeaderWindow(p,ORIGIN) as window:
            native=await ob.observe_ui(p,phase="denied_write",gesture_kind="NATIVE_FORM",
                locator=p.locator("#native"),causal_after=input_enter["observation_id"],**kwargs)
        self.assertEqual(window.result(),("NO_MATCH",()))
        self.assertEqual(native["request_count"],0)
        self.assertEqual(len(self.observed),2)
        with self.assertRaises(ValueError):
            await ob.observe_ui(p,phase="ordinary_create",gesture_kind="CLICK",locator=p.locator("#ordinary"),**kwargs)
        with self.assertRaises(ValueError):
            await ob.observe_ui(p,phase="read_only_login",gesture_kind="OBSERVE_ONLY",
                role_ref=SECOND,method="GET",path="/")

    async def test_real_key_group_no_raw_data(self):
        p=await self.page()
        async with AsyncRunHeaderWindow(p,ORIGIN) as window:
            for _ in range(2):
                await p.locator("#keyed").click()
                await p.wait_for_timeout(200)
            await p.locator("#ordinary").click()
            await p.wait_for_timeout(200)
        self.assertEqual(window.result(),("OBSERVED",("K1","K1","ABSENT")))
        self.assertNotIn("fixture-private",str(window.result()))
        self.assertEqual(len(self.observed),3)

    async def test_separate_context_and_reload_observation(self):
        p=await self.page()
        ob=BrowserJourneyObserver(SCOPE,ORIGIN)
        first=await ob.observe_ui(p,phase="refresh",role_ref=ROLE,gesture_kind="RELOAD",method="GET",path="/",
                                  logical_id_locator=p.locator("#record"))
        self.assertEqual(first["request_count"],1,first)
        self.assertEqual(first["requests"][0]["resource_type"],"document")
        pp=await self.page()
        second=await ob.observe_ui(pp,phase="read_only_view",role_ref=SECOND,gesture_kind="OBSERVE_ONLY",method="GET",path="/",visible_locator=pp.locator("#nonexistent"))
        self.assertFalse(second["ui_target_visible"])
        self.assertNotEqual(first["context_id"],second["context_id"])
        self.assertNotEqual(first["page_id"],second["page_id"])
        self.assertFalse(second["independently_verified"])

    async def test_ordinary_login_create_detail_refresh_relogin_readonly_fixture(self):
        """Real browser gestures; in-memory synthetic server state only.

        This is not independent DB readback and is never real owner proof.
        """
        import json
        records={}
        target_id="run-synthetic-01"
        detail_path=PATH+"/"+target_id
        login_path="/api/v1/auth/login"
        html="""<!doctype html><select id="role"><option>tester</option><option>reader</option></select>
        <button id="login" type="button">Login</button><button id="logout" type="button">Logout</button>
        <select id="device"><option value="virtual-01">Virtual 1</option></select>
        <select id="case"><option value="case-synthetic">Test case</option></select>
        <button id="create" type="button" hidden>Create</button><button id="detail" type="button">Details</button>
        <p id="record"></p><script>
        const create=document.querySelector('#create'),record=document.querySelector('#record');
        const role=()=>localStorage.getItem('fixture-role')||'none';
        const refresh=()=>{create.hidden=role()!=='tester'};
        const detail=async()=>{const r=await fetch('/api/v1/runs/run-synthetic-01',{headers:{'X-Fixture-Role':role()}});
          if(r.ok){record.innerText=(await r.json()).id;}};
        document.querySelector('#login').onclick=async()=>{
          const r=await fetch('/api/v1/auth/login',{method:'POST',body:document.querySelector('#role').value});
          if(r.ok){localStorage.setItem('fixture-role',(await r.json()).role);refresh();}
        };
        document.querySelector('#logout').onclick=()=>{localStorage.removeItem('fixture-role');record.innerText='';refresh();};
        create.onclick=async()=>{
          const r=await fetch('/api/v1/runs',{method:'POST',headers:{'X-Fixture-Role':role(),'Content-Type':'application/json'},
          body:JSON.stringify({device:document.querySelector('#device').value,test_case:document.querySelector('#case').value})});
          if(r.ok)record.innerText=(await r.json()).id;
        };
        document.querySelector('#detail').onclick=detail;
        refresh();if(role()!=='none')detail();
        </script>"""
        async def fresh():
            ctx=await self.browser.new_context(offline=True,permissions=[],service_workers="block")
            self.addAsyncCleanup(ctx.close)
            async def route(r):
                req=r.request
                if req.url==ORIGIN+"/":
                    await r.fulfill(status=200,body=html,content_type="text/html",
                        headers={"Content-Security-Policy":_CSP,"Permissions-Policy":_PERMISSIONS})
                    return
                status=403;value={}
                # Fixture service handles only its synthetic roles/records;
                # observation collector never reads body or credentials.
                if req.url==ORIGIN+login_path and req.method=="POST":
                    if req.post_data in ("tester","reader"):status=200;value={"role":req.post_data}
                elif req.url==ORIGIN+PATH and req.method=="POST":
                    if req.headers.get("x-fixture-role")=="tester":
                        body=json.loads(req.post_data)
                        records[target_id]={"id":target_id,**body}
                        status=201;value=records[target_id]
                elif req.url==ORIGIN+detail_path and req.method=="GET":
                    if req.headers.get("x-fixture-role") in ("tester","reader") and target_id in records:
                        status=200;value=records[target_id]
                await r.fulfill(status=status,content_type="application/json",body=json.dumps(value))
            await ctx.route("**/*",route)
            async def ws(w):await w.close(code=1008)
            await ctx.route_web_socket("**/*",ws)
            page=await ctx.new_page()
            await page.goto(ORIGIN+"/",wait_until="domcontentloaded")
            return page
        page=await fresh()
        ob=BrowserJourneyObserver(SCOPE,ORIGIN)
        async def observe(p,phase,role,gesture,method,path,selector=None,record=False,prior=None,visible=None):
            return await ob.observe_ui(p,phase=phase,role_ref=role,gesture_kind=gesture,
                method=method,path=path,locator=p.locator(selector) if selector else None,
                causal_after=prior["observation_id"] if prior else None,
                logical_id_locator=p.locator("#record") if record else None,
                visible_locator=p.locator(visible) if visible else None)
        login=await observe(page,"login",ROLE,"CLICK","POST",login_path,"#login",visible="#create")
        self.assertTrue(login["ui_target_visible"])
        await page.locator("#device").select_option("virtual-01")
        await page.locator("#case").select_option("case-synthetic")
        creation=await observe(page,"ordinary_create",ROLE,"CLICK","POST",PATH,"#create",True,login)
        self.assertEqual(creation["request_count"],1)
        self.assertEqual(records[target_id]["device"],"virtual-01")
        self.assertEqual(records[target_id]["test_case"],"case-synthetic")
        detail=await observe(page,"detail",ROLE,"CLICK","GET",detail_path,"#detail",True,creation)
        refreshed=await observe(page,"refresh",ROLE,"RELOAD","GET",detail_path,record=True,prior=detail)
        self.assertEqual(creation["logical_id_digest"],detail["logical_id_digest"])
        self.assertEqual(detail["logical_id_digest"],refreshed["logical_id_digest"])
        logout=await observe(page,"logout",ROLE,"CLICK","POST",login_path,"#logout",prior=refreshed,visible="#create")
        self.assertFalse(logout["ui_target_visible"])
        self.assertEqual(logout["observation_status"],"NO_MATCH")
        page2=await fresh()
        relogin=await observe(page2,"relogin",ROLE,"CLICK","POST",login_path,"#login",prior=logout,visible="#create")
        self.assertNotEqual(relogin["context_id"],login["context_id"])
        reopen=await observe(page2,"relogin_detail",ROLE,"CLICK","GET",detail_path,"#detail",True,relogin)
        self.assertEqual(reopen["logical_id_digest"],creation["logical_id_digest"])
        viewer=await fresh()
        await viewer.locator("#role").select_option("reader")
        readonly=await observe(viewer,"read_only_login",SECOND,"CLICK","POST",login_path,"#login",prior=reopen,visible="#create")
        self.assertFalse(readonly["ui_target_visible"])
        readonly_detail=await observe(viewer,"read_only_view",SECOND,"CLICK","GET",detail_path,"#detail",True,readonly)
        self.assertEqual(reopen["logical_id_digest"],readonly_detail["logical_id_digest"])
        for obs in (login,creation,detail,refreshed,logout,relogin,reopen,readonly,readonly_detail):
            self.assertFalse(obs["independently_verified"])
            self.assertTrue(obs["fixture_only"])
            self.assertEqual(obs["business_verdict"],"UNKNOWN")
            self.assertNotIn(target_id,str(obs))
        self.assertEqual(len(records),1)
