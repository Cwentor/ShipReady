"""Real Chromium workbench, actual synthetic A/B/C runs; controlled UI read timing.

Only exact loopback problem-card GETs are held or given an explicit simulated
failure. No model call, no external target, no response payload modification.
The alternate run D is an existing different same-project run (A).
"""
from __future__ import annotations
import json, os, re, time
from urllib.parse import parse_qs,urlsplit
from playwright.sync_api import expect,sync_playwright
import v2_browser_smoke as fixture


def exercise(base):
    checks=[];errors=[];unexpected=[];held=[]
    control={"mode":None,"target":None}
    origin=urlsplit(base)
    def check(label):checks.append(label)
    def match_response(response,target):
        u=urlsplit(response.url)
        return (u.scheme==origin.scheme and u.netloc==origin.netloc and u.path.endswith("/problem-cards")
                and parse_qs(u.query).get("retest_run_id")==[target] and response.request.method=="GET")
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=os.environ["SHIPREADY_CHROMIUM_EXECUTABLE"],
            chromium_sandbox=True,args=["--disable-dev-shm-usage"])
        ctx=browser.new_context(viewport={"width":1440,"height":900},service_workers="block")
        def gate(route):
            req=route.request;u=urlsplit(req.url)
            if u.scheme!=origin.scheme or u.netloc!=origin.netloc:
                unexpected.append("outside-verifier-origin")
                route.abort();return
            selected=parse_qs(u.query).get("retest_run_id")
            if (control["mode"] and req.method=="GET" and u.path.endswith("/problem-cards")
                    and selected==[control["target"]]):
                mode=control["mode"];control["mode"]=None
                if mode=="hold":
                    real=route.fetch(max_redirects=0)
                    assert real.status==200,"actual delayed backend response not 200"
                    held.append((route,real,selected[0]))
                    return
                if mode=="fail":
                    route.fulfill(status=503,content_type="application/json",json={"detail":"Controlled preview read failure"})
                    return
            route.continue_()
        ctx.route("**/*",gate)
        page=ctx.new_page();page.on("pageerror",lambda error:errors.append(str(error)))
        try:
            page.goto(base)
            page.get_by_role("button",name="升级工作台").click()
            fixture.selected_project(page,"A")
            case=fixture.create_case(page)
            d=fixture.execute(page,base,"PASS") # different eligible same-project run
            b=fixture.selected_project(page,"B",append=True)
            failed=fixture.execute(page,base,"FAIL")
            bid=failed["run_id"];did=d["run_id"]
            area=page.get_by_role("region",name="可复现问题清单")
            expect(area).to_be_visible()
            area.get_by_role("button",name="查看问题与修复路径").first.click()
            expect(area.get_by_text("3. 可能原因与具体源码")).to_be_visible(timeout=30000)
            source_data=page.request.get(base+"/api/v2/runs/"+bid+"/problem-cards").json()
            card=next(c for c in source_data["cards"] if c["case_id"]==case["case_id"] and c["actual"]==2125)
            assert card["source_candidates"] and source_data["model_calls"]==0
            ref=card["source_candidates"][0]
            nav=area.get_by_role("navigation",name="问题卡快速定位")
            nav.get_by_role("link",name="源码",exact=True).click()
            expect(area.get_by_role("heading",name="3. 可能原因与具体源码")).to_be_focused()
            area.get_by_role("button",name=f"{ref['path']}:{ref['start_line']}–{ref['end_line']} · {ref['symbol']}",exact=True).click()
            expect(area.locator(".v2-code-view")).to_be_visible(timeout=30000)
            nav.get_by_role("link",name="修改建议",exact=True).click()
            expect(area.get_by_role("heading",name="4. 修改建议")).to_be_focused()
            suggestion=next(s for s in card["suggestions"] if s.get("source_ref_id") in {r["ref_id"] for r in card["source_candidates"]})
            source_ref=next(r for r in card["source_candidates"] if r["ref_id"]==suggestion["source_ref_id"])
            area.get_by_role("button",name=f"{source_ref['path']}:{source_ref['start_line']} · {source_ref['symbol']}",exact=True).click()
            expect(area.locator(".v2-code-view")).to_be_visible(timeout=30000)
            expect(area.get_by_role("heading",name="3. 可能原因与具体源码")).to_be_focused()
            check("actual source shortcut and suggestion source binding")
            fixture.selected_project(page,"C",append=True)
            page.get_by_role("navigation",name="升级版运行记录").get_by_role("button",name=re.compile(bid[:12])).click()
            area.get_by_role("button",name="查看问题与修复路径").first.click()
            btn=area.get_by_role("button",name=re.compile("在当前目标快照运行 1 个精确关联用例"))
            expect(btn).to_be_enabled(timeout=90000)
            with page.expect_response(lambda response: response.url.endswith("/api/v2/runs") and response.request.method=="POST") as queued:
                btn.click()
            assert queued.value.status==202
            cid=queued.value.json()["run_id"]
            expect(page.get_by_role("link",name="HTML 报告",exact=True)).to_be_visible(timeout=90000)
            assert page.request.get(base+"/api/v2/runs/"+cid).json()["functional_status"]=="PASS"
            page.get_by_role("navigation",name="升级版运行记录").get_by_role("button",name=re.compile(bid[:12])).click()
            area.get_by_role("button",name="查看问题与修复路径").first.click()
            select=area.get_by_label("独立副本复测对照");expect(select).to_be_visible(timeout=30000)
            verify=area.get_by_role("button",name="核验选定复测")
            verified=area.get_by_text("复测状态：隔离副本版本对照已核验",exact=False)
            def read_actual(target):
                select.select_option(target)
                with page.expect_response(lambda response:match_response(response,target)) as resp:
                    verify.click()
                assert resp.value.status==200
                result=resp.value.json();assert result["run_id"]==bid and result["revision"]==b["revision"]
                return result
            value=read_actual(cid);expect(verified).to_be_visible(timeout=30000)
            c=next(row for row in value["cards"] if row["case_id"]==case["case_id"])
            assert c["retest"]["run_id"]==cid
            assert c["retest"]["status"]=="VERIFIED_ISOLATED_COMPARISON"
            # Manual approved fixed assertion: the actual behavior is verified,
            # but this case has not reverified a formal independent business rule.
            weak=[r for r in c["retest"]["case_results"] if r.get("purpose")=="original_failure" and
                  r.get("classification")=="FAIL_TO_PASS" and r.get("independent_rule_reverified") is False]
            assert weak,"expected actual manual-rule fixture; cannot use a synthetic replacement"
            observed=c["observed_comparison"]
            assert observed["status"]=="VERIFIED_BEHAVIOR_COMPARISON" and observed["baseline_run_id"]==bid and observed["current_run_id"]==cid
            assert observed["baseline_revision"]==b["revision"] and observed["case_version"]==case["case_version"]
            assert observed["assertion_id"]==c["assertion_id"] and observed["expected"]==5500
            assert observed["baseline_status"]=="FAIL" and observed["current_status"]=="PASS"
            assert (observed["baseline_actual"],observed["current_actual"])==(2125,5500)
            print(json.dumps({"actual_dual_response":True,"retest":c["retest"]["status"],
                              "independent_rule_reverified":weak[0]["independent_rule_reverified"],
                              "behavior":observed["status"],"scope_exact":True,
                              "expected":observed["expected"],"before":observed["baseline_actual"],
                              "after":observed["current_actual"]},ensure_ascii=False),flush=True)
            # The text check reproduces the R3 omission independent of any new selector.
            expect(area.get_by_text("已核验的实际行为对照",exact=True)).to_be_visible(timeout=5000)
            behavior=area.get_by_test_id("verified-behavior-comparison")
            expect(behavior).to_be_visible(timeout=5000)
            expect(behavior.get_by_text(re.compile(r"^固定断言："))).to_be_visible()
            expect(behavior.get_by_text("断言失配",exact=False)).to_be_visible()
            expect(behavior.get_by_text("2125",exact=False)).to_be_visible()
            expect(behavior.get_by_text("5500",exact=False).first).to_be_visible()
            expect(behavior.get_by_text("不代表正式业务通过",exact=False)).to_be_visible()
            expect(area.get_by_text("规则或证据未完整复核",exact=True)).to_be_visible()
            expect(area.get_by_text("失败 → 通过",exact=True)).to_have_count(0)
            check("actual C isolated comparison and separate verified observed behavior, not formal business PASS")
            select.select_option(did)
            expect(verified).to_have_count(0);expect(behavior).to_have_count(0)
            expect(area.get_by_text("当前选择没有匹配",exact=False)).to_be_visible()
            check("C→D hides both previous verified comparison blocks before another query")
            def hold(target):
                select.select_option(target);control.update(mode="hold",target=target);verify.click()
                end=time.monotonic()+60
                while not held and time.monotonic()<end:
                    page.wait_for_timeout(50)
                assert len(held)==1 and held[0][2]==target,"missing one held genuine response"
            def release(target):
                route,real,chosen=held.pop(0);assert chosen==target
                with page.expect_response(lambda response:match_response(response,target)) as response:
                    route.fulfill(response=real)
                assert response.value.status==200 and response.value.finished() is None
                page.evaluate("new Promise(resolve=>setTimeout(resolve,0))")
            hold(cid)
            expect(area.get_by_text("正在核验所选复测",exact=False)).to_be_visible()
            select.select_option(did);select.select_option(cid);release(cid)
            expect(verified).to_have_count(0);expect(behavior).to_have_count(0)
            expect(area.get_by_text("当前选择没有匹配",exact=False)).to_be_visible()
            check("real late response C→D→C cannot restore either comparison")
            read_actual(cid);expect(verified).to_be_visible(timeout=30000);expect(behavior).to_be_visible()
            check("fresh C can still verify both blocks after invalidation")
            hold(did);select.select_option("");release(did)
            expect(verified).to_have_count(0);expect(area.get_by_text("已核验的实际行为对照")).to_have_count(0)
            check("cancel held D read hides all comparison results")
            read_actual(cid);expect(verified).to_be_visible(timeout=30000)
            select.select_option(did);control.update(mode="fail",target=did)
            with page.expect_response(lambda response:match_response(response,did)) as failure:verify.click()
            assert failure.value.status==503
            expect(area.get_by_role("alert")).to_be_visible(timeout=20000)
            expect(verified).to_have_count(0);expect(behavior).to_have_count(0)
            expect(area.get_by_text("当前选择没有匹配",exact=False)).to_be_visible()
            check("explicit controlled HTTP failure does not expose either C comparison")
            read_actual(cid);expect(verified).to_be_visible(timeout=30000)
            select.select_option("")
            expect(verified).to_have_count(0);expect(behavior).to_have_count(0)
            check("valid C then unselect clears both comparison blocks")
            assert not errors and not unexpected and not held,(errors,unexpected,held)
            print(json.dumps({"checks":checks,"passed":len(checks),"total":len(checks),
                              "actual_runs":{"B":"FAIL","C":"PASS","alternate_D":"PASS"},
                              "injected_http_failure":"controlled 503, not native server error","model_calls":0,
                              "external_origin_attempts":len(unexpected),"page_errors":len(errors)},ensure_ascii=False))
        finally:
            for route,_,_ in held:
                try:route.abort()
                except Exception:pass
            browser.close()

if __name__=="__main__":
    fixture.exercise=exercise;fixture.main()
