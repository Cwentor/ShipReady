"""Model-free snapshot exploration: no business verdicts and no target writes.

Only local immutable static snapshots may be rendered. The same strict CSP,
offline sandbox and verified bytes as normal v2 execution remain mandatory.
Service, combined, source and owner targets get static discovery only.
"""
from __future__ import annotations

import asyncio
import re
from pathlib import PurePosixPath
from threading import Lock
from urllib.parse import urlsplit

from fastapi import APIRouter, Request, Body
from pydantic import BaseModel, ConfigDict, Field
from .v2_projects import get_revision, read_static_asset, snapshot_root, _reject_query
from .v2_project_profile import get_project_profile
from .v2_common import error, new_id, utc_now
from .runtime_trace import safe_policy_path
from .project_runner import _open_sandboxed_browser, _PERMISSIONS
from .v2_execution import _CSP, _ORIGIN

router = APIRouter()
_SCHEMA = "shipready.exploration/v1"
_MAX_PAGES = 5
_MAX_REQ = 160
_MAX_BYTES = 12 * 1024 * 1024
_GATE = Lock()
_FIELD_KINDS = frozenset("text password email number search tel checkbox radio file hidden date datetime-local url range color submit button reset time month week image select textarea other".split())
# No text, labels, href queries, input values, DOM HTML or arbitrary JS returned.
_DOM = """() => {
  const max=60; const fields=['text','password','email','number','search','tel',
    'checkbox','radio','file','hidden','date','datetime-local','url','range',
    'color','submit','button','reset','time','month','week','image'];
  const forms=Array.from(document.forms).slice(0,max);
  return {
    document_ready:['loading','interactive','complete'].includes(document.readyState)?document.readyState:'unknown',
    forms:forms.map(f=>({method:f.method==='post'?'POST':f.method==='get'?'GET':'OTHER',
      action:f.getAttribute('action')||null, fields:Array.from(f.elements).slice(0,max).map(el=>{
        const t=el.tagName.toLowerCase(); const k=(el.type||'').toLowerCase();
        return {kind:t==='input'?(fields.includes(k)?k:'other'):['select','textarea','button'].includes(t)?t:'other',
          required:el.required===true, disabled:el.disabled===true};
      }),field_count:f.elements.length})),
    form_count:document.forms.length,
    anchor_count:document.links.length,
    links:Array.from(document.links).slice(0,max).map(a=>a.getAttribute('href')),
    button_count:document.querySelectorAll('button,[role=button],input[type=button],input[type=submit]').length,
    heading_count:document.querySelectorAll('h1,h2,h3').length
  };
}"""


class ExploreInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    paths: list[str] = Field(min_length=1, max_length=_MAX_PAGES)
    confirm_readonly: bool


def _safe(path):
    return isinstance(path,str) and bool(safe_policy_path(path)) and len(path)<=220


def _path_candidates(project):
    if project.get("mode")!="static" or not project.get("can_run"):
        return []
    root=project.get("asset_root") or ""
    paths=[]
    entry=project.get("entry_url") or "/"
    if _safe(entry):paths.append(entry)
    for f in project.get("files") or []:
        p=f["path"]
        if root:
            if not p.startswith(root+"/"):continue
            p=p[len(root)+1:]
        if PurePosixPath(p).suffix.lower() not in {".html",".htm"}:continue
        route="/"+p
        if _safe(route) and route not in paths:paths.append(route)
        if len(paths)>=60:break
    return paths


def _scope(project):
    return {k:project[k] for k in ("project_id","revision","content_digest","mode")}


def _preview(project):
    profile=get_project_profile(project["project_id"],project["revision"])
    if any(profile.get(k)!=project[k] for k in ("project_id","revision","content_digest")):
        error(409,"EXPLORATION_SCOPE_CHANGED","快照画像与探索范围不一致。")
    paths=_path_candidates(project)
    return {"schema":_SCHEMA,**_scope(project),"status":"READY" if paths else "BLOCKED",
            "scope":{"lane":"STRICT_SANDBOX","model_calls":0,"writes":False,"paths":[]},
            "selectable_paths":paths,
            "pages":profile.get("pages",[])[:40],"forms":profile.get("forms",[])[:40],
            "routes":profile.get("api_endpoints",[])[:40],
            "observations":[], "runtime_pages":[],
            "limitations":["静态线索不是实际运行证据；无文档也可以探索。",
                "仅离线渲染选定快照页；所有请求由严格沙箱拦截。不会填表、提交、点击、调用模型或连接真实服务。",
                "已观察现象不等于业务缺陷；源缺失、服务未核验、受阻交互均保留未知。",
                "本次诊断只返回脱敏观察摘要，不建立正式验收运行或替代已封存证据。"],
            "reason_code":None if paths else "TARGET_REQUIRES_SEPARATE_AUTHORIZED_EXECUTION"}


def _route_hint(raw, base):
    # Return only bounded same-origin literal path; discard all query/fragment,
    # external addresses, credentials and dynamic/opaque text.
    if not isinstance(raw,str) or len(raw)>220 or not raw: return None
    try:
        from urllib.parse import urljoin
        p=urlsplit(urljoin(_ORIGIN+base,raw))
        if p.scheme+"://"+p.netloc!=_ORIGIN or p.query or p.fragment or not _safe(p.path):
            return None
        return p.path
    except Exception:return None


async def _render(browser, project, path):
    context=await browser.new_context(viewport={"width":1280,"height":860},
        device_scale_factor=1,locale="en-US",timezone_id="UTC",service_workers="block",
        offline=True,accept_downloads=False,reduced_motion="reduce",permissions=[])
    stats={"page_errors":0,"console_errors":0,"policy_blocks":0,"missing_assets":0,
           "unavailable_assets":0,"request_failures":0,"fulfilled":0,"requests":0,
           "served_bytes":0,"popup_blocked":0,"websocket_blocked":0}
    missing_paths=set()
    result={"path":path,"status":"UNKNOWN","reason_code":None,"scope":"offline_snapshot",
            "form_count":None,"forms":[],"links":[],"anchor_count":None,"button_count":None,
            "heading_count":None,"observations":[]}
    try:
        page=await context.new_page()
        page.set_default_timeout(2000)
        navigation_used=False
        def count(key):
            stats[key]=min(10000,stats[key]+1)
        page.on("pageerror",lambda _err:count("page_errors"))
        page.on("console",lambda msg:count("console_errors") if msg.type=="error" else None)
        page.on("requestfailed",lambda _req:count("request_failures"))
        async def pop(popup):
            count("popup_blocked")
            await popup.close()
        context.on("page",pop)
        async def ws(socket):
            count("websocket_blocked")
            await socket.close(code=1008,reason="Offline exploration")
        if not hasattr(context,"route_web_socket"):
            result.update(status="BLOCKED",reason_code="WEBSOCKET_GUARD_UNAVAILABLE")
            return result
        await context.route_web_socket("**/*",ws)
        async def route_request(route):
            nonlocal navigation_used
            req=route.request
            count("requests")
            try:
                parsed=urlsplit(req.url)
                if (stats["requests"]>_MAX_REQ or parsed.scheme+"://"+parsed.netloc!=_ORIGIN
                        or req.method!="GET" or req.frame!=page.main_frame):
                    count("policy_blocks");await route.abort("blockedbyclient");return
                if req.is_navigation_request():
                    if navigation_used or parsed.path!=path or parsed.query:
                        count("policy_blocks");await route.abort("blockedbyclient");return
                    navigation_used=True
                from fastapi import HTTPException
                try:
                    data,mime=read_static_asset(project["project_id"],project["revision"],parsed.path)
                except HTTPException as exc:
                    if exc.status_code==404:
                        count("missing_assets")
                        if _safe(parsed.path) and len(missing_paths)<12:missing_paths.add(parsed.path)
                    else:count("unavailable_assets")
                    await route.abort("blockedbyclient");return
                if stats["served_bytes"]+len(data)>_MAX_BYTES:
                    count("policy_blocks");await route.abort("blockedbyclient");return
                stats["served_bytes"]+=len(data)
                await route.fulfill(status=200,content_type=mime,body=data,headers={
                    "Content-Security-Policy":_CSP,"Permissions-Policy":_PERMISSIONS,
                    "Referrer-Policy":"no-referrer","X-Content-Type-Options":"nosniff","Cache-Control":"no-store"})
                count("fulfilled")
            except Exception:
                count("unavailable_assets")
                try:await route.abort("blockedbyclient")
                except Exception:pass
        await context.route("**/*",route_request)
        try:
            response=await page.goto(_ORIGIN+path,wait_until="domcontentloaded",timeout=4500)
            if response is None or response.status!=200 or urlsplit(page.url).path!=path:
                raise RuntimeError("navigation unconfirmed")
            # Bounded observation window, not a promise all async work is complete.
            await page.wait_for_timeout(600)
            if page.url!=_ORIGIN+path:raise RuntimeError("page identity changed")
            dom=await asyncio.wait_for(page.evaluate(_DOM),timeout=2)
            # Page script can monkeypatch DOM APIs. Treat all returned values
            # as untrusted data; retain only exact enums, bounded counts and
            # safe literal paths, never arbitrary page-returned fields.
            def n(value):
                if type(value) is not int or value<0:raise ValueError
                return min(value,10000)
            if not isinstance(dom,dict) or not isinstance(dom["forms"],list) or not isinstance(dom["links"],list):
                raise ValueError
            counts={k:n(dom[k]) for k in ("form_count","anchor_count","button_count","heading_count")}
            forms=[]
            for f in dom["forms"][:60]:
                if not isinstance(f,dict) or f["method"] not in ("GET","POST","OTHER") or not isinstance(f["fields"],list):raise ValueError
                fields=[]
                for el in f["fields"][:60]:
                    if (not isinstance(el,dict) or el["kind"] not in _FIELD_KINDS or
                            type(el["required"]) is not bool or type(el["disabled"]) is not bool):raise ValueError
                    fields.append({k:el[k] for k in ("kind","required","disabled")})
                forms.append({"method":f["method"],"action_path":_route_hint(f["action"],path),
                    "field_count":n(f["field_count"]),"fields":fields,"submit_executed":False})
            links=sorted({p for a in dom["links"][:60] if (p:=_route_hint(a,path))})
            result.update(status="OBSERVED",reason_code=None,**counts,forms=forms,links=links)
        except Exception:
            result.update(status="UNKNOWN",reason_code="PAGE_RENDER_NOT_CONFIRMED")
    finally:
        await context.close()
        result["counts"]=stats
        result["missing_asset_paths"]=sorted(missing_paths)
        for key,kind in (("page_errors","BROWSER_PAGE_ERROR"),("console_errors","BROWSER_CONSOLE_ERROR"),
            ("missing_assets","SNAPSHOT_RESOURCE_MISSING"),("policy_blocks","POLICY_BLOCKED_REQUEST"),
            ("unavailable_assets","RESOURCE_UNVERIFIED"),("popup_blocked","POPUP_BLOCKED"),
            ("websocket_blocked","WEBSOCKET_BLOCKED")):
            if stats[key]:
                result["observations"].append({"observation_id":new_id("expl"),"kind":kind,
                    "path":path,"count":stats[key],"status":"OBSERVED","business_verdict":"UNKNOWN",
                    "source_kind":"client_observed","reproduce":{"action":"open_snapshot_page","path":path,
                        "window_ms":600,"lane":"STRICT_SANDBOX"}})
    return result


async def explore_revision(project, requested:ExploreInput):
    result=_preview(project)
    if not requested.confirm_readonly:
        error(422,"EXPLORATION_CONFIRMATION_REQUIRED","请明确确认只读快照探索。")
    if len(set(requested.paths))!=len(requested.paths) or any(not _safe(p) for p in requested.paths):
        error(422,"INVALID_EXPLORATION_SCOPE","页面范围无效或重复。")
    if result["status"]=="BLOCKED":return result
    if not set(requested.paths)<=set(result["selectable_paths"]):
        error(422,"EXPLORATION_PATH_NOT_REGISTERED","只能选择当前快照中的页面。")
    snapshot_root(project["project_id"],project["revision"])
    result["scope"]["paths"]=list(requested.paths)
    result["exploration_id"]=new_id("exploration")
    result["captured_at"]=utc_now()
    if not _GATE.acquire(blocking=False):
        error(409,"EXPLORATION_BUSY","已有快照探索在运行。")
    try:
        from playwright.async_api import async_playwright
        async with async_playwright() as pw:
            browser=await _open_sandboxed_browser(pw)
            try:
                for path in requested.paths:
                    row=await asyncio.wait_for(_render(browser,project,path),timeout=9)
                    result["runtime_pages"].append(row)
                    result["observations"].extend(row["observations"])
            finally:await browser.close()
        result["status"]="OBSERVED" if all(p["status"]=="OBSERVED" for p in result["runtime_pages"]) else "UNKNOWN"
        result["reason_code"]=None if result["status"]=="OBSERVED" else "INCOMPLETE_RENDER"
    except Exception:
        result.update(status="BLOCKED" if not result["runtime_pages"] else "UNKNOWN",
                      reason_code="BROWSER_RUN_UNAVAILABLE")
    finally:
        _GATE.release()
    return result


@router.get("/projects/{project_id}/revisions/{revision}/exploration")
def preview_exploration(project_id:str,revision:str,request:Request):
    _reject_query(request)
    return _preview(get_revision(project_id,revision))


@router.post("/projects/{project_id}/revisions/{revision}/exploration")
async def run_exploration(project_id:str,revision:str,request:Request,body:ExploreInput=Body(...)):
    _reject_query(request)
    return await explore_revision(get_revision(project_id,revision),body)
