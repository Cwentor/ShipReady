"""Actual V6 personal UI/isolated-demo feature organization checks.

Synthetic local project, real auth + committed backend + built Vue. No real
credentials, target execution, model requests, or user source modification.
"""
from __future__ import annotations

import os
from pathlib import Path
import secrets
import tempfile

from playwright.sync_api import sync_playwright, expect, Error
from qa.scenario_ui_smoke import live
from shipready.api import create_app
from shipready.v2_common import request_scope
from shipready.v2_projects import create_revision, snapshot_root


def seed(directory):
    with request_scope(directory):
        files=[{"path":"billing.py","content":"def calculate_invoice():\n    return 1\n"},
               {"path":"warehouse.py","content":"def submit_stock():\n    return 2\n"}]
        a=create_revision({"name":"Independent feature organization","mode":"source","files":files})
        b=create_revision({"mode":"source","parent_revision":a["revision"],"files":[
            {"path":"billing.py","content":"def calculate_invoice():\n    return 2\n"},files[1]]},a["project_id"])
        return a,b


def context(browser,origin):
    c=browser.new_context(viewport={"width":1366,"height":768},service_workers="block")
    c.route("**/*",lambda r:r.continue_() if r.request.url.startswith(origin+"/") else r.abort())
    return c


def capture(p,name):
    out=os.environ.get("SHIPREADY_V6_LABEL_UI_EVIDENCE")
    if out:
        path=Path(out);path.mkdir(parents=True,exist_ok=True)
        p.screenshot(path=path/name)


def endpoint(origin,meta):
    return f"{origin}/api/v6/projects/{meta['project_id']}/revisions/{meta['revision']}"


def get_tree(p,origin,meta):
    r=p.request.get(endpoint(origin,meta)+"/feature-tree")
    assert r.status==200
    return r.json()


def personal(browser,origin,a,b):
    c=context(browser,origin);p=c.new_page();seen=[];errors=[]
    p.on("request",lambda r:seen.append((r.method,r.url)))
    p.on("pageerror",lambda e:errors.append(type(e).__name__))
    try:
        p.goto(origin)
        expect(p.get_by_role("heading",name="建立本机个人账号")).to_be_visible()
        p.locator("input[name=username]").fill("qa_feature_user")
        p.locator("input[name=password]").fill(secrets.token_hex(20))
        p.get_by_role("button",name="建立账号并登录").click()
        expect(p.get_by_role("main",name="问题审阅工作台")).to_be_visible(timeout=20000)
        expect(p.get_by_label("当前目标版本")).to_have_value(b["revision"],timeout=20000)
        tree=get_tree(p,origin,b);mods={m["path"]:m for m in tree["nodes"]}
        bill,warehouse=mods["billing.py"],mods["warehouse.py"]
        leaf=next(n for n in bill["children"] if any(r["symbol"]=="calculate_invoice" for r in n["source_refs"]))
        mid,other,feature=bill["id"],warehouse["id"],leaf["id"]
        def module(mid):return p.locator(f'[data-feature-module="{mid}"]')
        def node(fid):return p.locator(f'[data-feature-id="{fid}"]')
        def editor():return p.get_by_test_id("feature-label-editor")
        def show_features():
            # The simplified static workspace starts with the tree collapsed,
            # including after switching revisions. Verify the panel is open
            # before using visibility to assert that stale editors are gone.
            toggle=p.get_by_role("button",name="浏览功能",exact=True)
            expect(toggle).to_have_attribute("aria-expanded","false",timeout=20000)
            toggle.click()
            expect(p.get_by_role("button",name="收起功能列表",exact=True)).to_have_attribute("aria-expanded","true")
            expect(p.locator(".v6-feature-tree")).to_be_visible(timeout=20000)
        def open_module(mid):
            expect(module(mid)).to_be_visible(timeout=20000)
            if not module(mid).evaluate("el=>el.open"): module(mid).locator("summary").click()
        def open_edit(fid):
            p.get_by_test_id("feature-edit-"+fid).click()
            expect(editor()).to_be_visible()
            expect(p.get_by_test_id("feature-label-name")).to_be_visible(timeout=20000)
        def label(fid):
            r=p.request.get(endpoint(origin,b)+"/feature-labels/"+fid)
            assert r.status==200
            return r.json()
        show_features()
        expect(module(mid)).to_be_visible(timeout=20000)
        assert p.locator("[data-feature-id]").count()==0, "collapsed modules still render all leaf nodes"
        open_module(mid)
        expect(node(feature)).to_be_visible()
        assert "问题数未知" in node(feature).inner_text()
        open_edit(feature)
        assert label(feature)["version"]==0
        expect(p.get_by_test_id("feature-label-save")).to_be_disabled()
        p.get_by_test_id("feature-label-name").fill("发票对象审阅")
        p.get_by_test_id("feature-label-parent").select_option(other)
        # An independent same-origin write creates a newer record while the
        # actual UI has a dirty stale draft. Do not put auth values in logs.
        session=p.request.get(origin+"/api/v6/auth/session").json()
        r=p.request.put(endpoint(origin,b)+"/feature-labels/"+feature,
            headers={"Origin":origin,"X-ShipReady-CSRF":session["csrf_token"],"Content-Type":"application/json"},
            data={"expected_version":0,"manual_label":"另一窗口已保存","manual_parent":None})
        assert r.status==200
        p.get_by_test_id("feature-label-save").click()
        expect(editor().get_by_role("alert")).to_contain_text("较新标注")
        expect(p.get_by_test_id("feature-label-save")).to_be_disabled()
        expect(p.get_by_test_id("feature-label-name")).to_have_value("发票对象审阅")
        p.get_by_test_id("feature-label-reload").click()
        expect(editor().get_by_role("status").filter(has_text="已重新读取最新记录")).to_be_visible(timeout=20000)
        expect(p.get_by_test_id("feature-label-name")).to_have_value("发票对象审阅")
        p.get_by_test_id("feature-label-save").click()
        expect(editor().get_by_role("status").filter(has_text="已保存本地显示调整")).to_be_visible(timeout=20000)
        expect(p.get_by_test_id("feature-label-save")).to_be_disabled()
        actual=label(feature)
        assert actual["version"]==2 and actual["manual_label"]=="发票对象审阅" and actual["manual_parent"]==other
        expect(module(other).locator(f'[data-feature-id="{feature}"]')).to_be_visible(timeout=20000)
        assert module(mid).locator(f'[data-feature-id="{feature}"]').count()==0
        capture(p,"v6-feature-manual-organization.png")
        # Real source selection stays at original source despite display grouping.
        module(other).locator(f'[data-feature-id="{feature}"]').get_by_role("button",name="发票对象审阅",exact=True).click()
        expect(editor()).not_to_be_visible(timeout=20000)
        scoped=p.request.get(endpoint(origin,b)+"/feature-tree",params={"scope":"feature:"+feature}).json()
        assert scoped["scope_resolution"]["paths"]==["billing.py"]
        assert scoped["scope_resolution"]["source_ref_ids"]==leaf["source_ref_ids"]
        expect(module(mid)).to_be_visible(timeout=20000)
        open_module(mid)
        expect(node(feature)).to_be_visible(timeout=20000)
        open_edit(feature)
        p.get_by_test_id("feature-label-reset").click()
        expect(editor().get_by_role("status").filter(has_text="已保存本地显示调整")).to_be_visible(timeout=20000)
        expect(p.get_by_test_id("feature-label-reset")).to_be_disabled()
        restored=label(feature)
        assert restored["version"]==3 and restored["manual_label"] is None and restored["manual_parent"] is None
        history=p.request.get(endpoint(origin,b)+"/feature-labels/"+feature+"/history").json()
        assert [r["version"] for r in history["rows"]]==[3,2,1]
        # Unsaved draft blocks project-version switching until acknowledged;
        # stale old-content DOM is cleared, no implicit save.
        p.get_by_test_id("feature-label-name").fill("未保存的名称")
        expect(p.get_by_test_id("feature-label-dirty")).to_be_visible()
        p.once("dialog",lambda d:d.dismiss())
        p.get_by_label("当前目标版本").select_option(a["revision"])
        expect(p.get_by_label("当前目标版本")).to_have_value(b["revision"])
        expect(p.get_by_test_id("feature-label-name")).to_have_value("未保存的名称")
        p.once("dialog",lambda d:d.accept())
        p.get_by_label("当前目标版本").select_option(a["revision"])
        expect(p.get_by_label("当前目标版本")).to_have_value(a["revision"],timeout=20000)
        show_features()
        expect(editor()).not_to_be_visible()
        old=get_tree(p,origin,a);old_module=next(x for x in old["nodes"] if x["path"]=="billing.py")
        old_leaf=next(x for x in old_module["children"] if any(r["symbol"]=="calculate_invoice" for r in x["source_refs"]))
        assert old_leaf["id"]!=feature and old_leaf["label_version"]==0
        # Delayed old GET returns an actual server response, not a mock;
        # changing version must abort/ignore it and clear the editor.
        open_module(old_module["id"])
        held=[];hold_errors=[]
        exact=endpoint(origin,a)+"/feature-labels/"+old_leaf["id"]
        def hold(route):
            try:held.append((route,route.fetch(max_redirects=0,timeout=8000)))
            except Error as exc:hold_errors.append(type(exc).__name__)
        p.route(exact,hold)
        p.get_by_test_id("feature-edit-"+old_leaf["id"]).click()
        expect(editor().get_by_text("读取当前标注…")).to_be_visible()
        for _ in range(160):
            if held or hold_errors:break
            p.wait_for_timeout(50)
        assert len(held)==1 and held[0][1].status==200 and not hold_errors,"old same-origin response not captured in bounded window"
        p.get_by_label("当前目标版本").select_option(b["revision"])
        expect(p.get_by_label("当前目标版本")).to_have_value(b["revision"],timeout=20000)
        show_features()
        expect(editor()).not_to_be_visible(timeout=20000)
        try:held[0][0].fulfill(response=held[0][1])
        except Error:pass  # AbortController may have already cancelled the old request
        p.unroute(exact,hold)
        expect(editor()).not_to_be_visible()
        assert label(feature)["version"]==3
        assert not any(m=="POST" and ("/analysis" in url or url.endswith("/runs")) for m,url in seen)
        assert not errors, errors
        print("PASS personal actual editor: collapse/lazy, stale recovery, reparent exact source scope, reset/history, unsaved version guard, delayed GET rejected",flush=True)
    finally:c.close()


def demo(browser,origin):
    c=context(browser,origin);p=c.new_page();requests=[]
    p.on("request",lambda r:requests.append((r.method,r.url)))
    try:
        p.goto(origin)
        expect(p.get_by_role("heading",name="打开离线演示")).to_be_visible()
        p.get_by_role("button",name="进入演示工作台").click()
        expect(p.get_by_role("main",name="问题审阅工作台")).to_be_visible(timeout=30000)
        p.get_by_role("tab",name="功能树").click()
        expect(p.locator(".v6-feature-tree")).to_be_visible(timeout=30000)
        expect(p.locator(".v6-feature-tree").get_by_text("演示功能树只读")).to_be_visible()
        mod=p.locator("[data-feature-module]").first
        expect(mod).to_be_visible(timeout=30000)
        mod.locator("summary").click()
        assert p.locator("[data-testid^='feature-edit-']").count()==0
        assert not any(m in ("PUT","POST") and "/feature-labels/" in u for m,u in requests)
        print("PASS actual demo feature tree readonly; no edit/write",flush=True)
    finally:c.close()


def main():
    assert os.environ.get("SHIPREADY_CHROMIUM_EXECUTABLE"),"pinned sandboxable browser required"
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=os.environ["SHIPREADY_CHROMIUM_EXECUTABLE"],
                                   headless=True,chromium_sandbox=True,args=["--disable-background-networking"])
        try:
            with tempfile.TemporaryDirectory(prefix="sr-v6-label-personal-") as tmp:
                directory=Path(tmp);a,b=seed(directory)
                with live(create_app(data_dir=directory,auth_mode="personal")) as origin:
                    personal(browser,origin,a,b)
                with request_scope(directory):
                    snapshot_root(a["project_id"],a["revision"])
                    snapshot_root(b["project_id"],b["revision"])
            with tempfile.TemporaryDirectory(prefix="sr-v6-label-demo-") as tmp,live(create_app(data_dir=Path(tmp),auth_mode="demo")) as origin:
                demo(browser,origin)
        finally:browser.close()


if __name__=="__main__":main()
