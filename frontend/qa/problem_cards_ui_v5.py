"""Public synthetic browser smoke for V5 problem-card workflow.
The existing public upgrade fixture is NOT AutoTest or independent blind QA.
"""
from __future__ import annotations
import os, re, json
from pathlib import Path
from playwright.sync_api import expect, sync_playwright
import v2_browser_smoke as baseline

def exercise(base):
    errors=[]
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=os.environ.get("SHIPREADY_CHROMIUM_EXECUTABLE"),
                                  chromium_sandbox=True,args=["--disable-dev-shm-usage"])
        page=browser.new_page(viewport={"width":1440,"height":900})
        page.on("pageerror",lambda e:errors.append(str(e)))
        try:
            page.goto(base)
            page.get_by_role("button",name="升级工作台").click()
            a=baseline.selected_project(page,"A")
            case=baseline.create_case(page)
            run_a=baseline.execute(page,base,"PASS")
            b=baseline.selected_project(page,"B",append=True)
            fail=baseline.execute(page,base,"FAIL")
            rid=fail["run_id"]
            area=page.get_by_role("region",name="可复现问题清单")
            expect(area).to_be_visible()
            expect(area.get_by_role("button",name="查看问题与修复路径").first).to_be_visible(timeout=45000)
            area.get_by_role("button",name="查看问题与修复路径").first.click()
            expect(area.get_by_text("3. 可能原因与具体源码")).to_be_visible(timeout=30000)
            # Independently read one immutable run's local API, not another
            # project's similar title. No model invocation.
            r=page.request.get(base+"/api/v2/runs/"+rid+"/problem-cards")
            assert r.status==200,r.text()
            payload=r.json()
            assert payload["model_calls"]==0 and payload["revision"]==b["revision"]
            card=next(c for c in payload["cards"] if c["case_id"]==case["case_id"] and c["actual"]==2125)
            assert card["expected"]==5500 and card["difference"]==-3375,card
            assert card["source_candidates"] and len(card["source_candidates"])<=3,card
            assert card["impact_paths"],card
            ref=card["source_candidates"][0]
            source_button=area.get_by_role("button",name=f"{ref['path']}:{ref['start_line']}–{ref['end_line']} · {ref['symbol']}",exact=True)
            expect(source_button).to_be_visible(timeout=90000)
            source_button.click()
            expect(area.locator(".v2-code-view")).to_be_visible(timeout=30000)
            baseline.screenshot(page,"V5-01-actual-problem-card")
            if baseline.EVIDENCE:
                area.get_by_role("heading",name="可复现问题清单").scroll_into_view_if_needed()
                page.screenshot(path=Path(baseline.EVIDENCE)/"V5-01-problem-viewport.png")
            # Use saved B card on selected C snapshot; no automatic patch.
            c=baseline.selected_project(page,"C",append=True)
            page.get_by_role("navigation",name="升级版运行记录").get_by_role("button",name=re.compile(rid[:12])).click()
            expect(area.get_by_role("button",name="查看问题与修复路径").first).to_be_visible(timeout=30000)
            area.get_by_role("button",name="查看问题与修复路径").first.click()
            btn=area.get_by_role("button",name=re.compile("在当前目标快照运行 1 个精确关联用例"))
            expect(btn).to_be_enabled(timeout=90000)
            with page.expect_response(lambda x:x.url.endswith("/api/v2/runs") and x.request.method=="POST") as queued:
                btn.click()
            assert queued.value.status==202,queued.value.text()
            req=queued.value.request.post_data_json
            assert req["revision"]==c["revision"] and req["case_versions"]=={case["case_id"]:case["case_version"]}
            crid=queued.value.json()["run_id"]
            expect(page.get_by_role("link",name="HTML 报告",exact=True)).to_be_visible(timeout=90000)
            actual=page.request.get(base+"/api/v2/runs/"+crid).json()
            assert actual["functional_status"]=="PASS"
            page.get_by_role("navigation",name="升级版运行记录").get_by_role("button",name=re.compile(rid[:12])).click()
            expect(area.get_by_role("button",name="查看问题与修复路径").first).to_be_visible(timeout=30000)
            area.get_by_role("button",name="查看问题与修复路径").first.click()
            expect(area.get_by_label("独立副本复测对照")).to_be_visible(timeout=30000)
            area.get_by_label("独立副本复测对照").select_option(crid)
            area.get_by_role("button",name="核验选定复测").click()
            expect(area.get_by_text("复测状态：隔离副本版本对照已核验",exact=False)).to_be_visible(timeout=90000)
            result=page.request.get(base+"/api/v2/runs/"+rid+"/problem-cards?retest_run_id="+crid).json()
            result_card=next(c for c in result["cards"] if c["case_id"]==case["case_id"] and c["actual"]==2125)
            assert any(x["classification"]=="FAIL_TO_PASS" for x in result_card["retest"]["case_results"])
            assert result_card["retest"]["patch_bound"] is False, "No live model patch in this public fixture"
            baseline.screenshot(page,"V5-02-actual-isolated-retest")
            if baseline.EVIDENCE:
                area.get_by_text("复测状态：隔离副本版本对照已核验",exact=False).scroll_into_view_if_needed()
                page.screenshot(path=Path(baseline.EVIDENCE)/"V5-02-retest-viewport.png")
            if baseline.EVIDENCE:
                (Path(baseline.EVIDENCE)/"public-problem-card.json").write_text(json.dumps(result,ensure_ascii=False,indent=2),"utf-8")
            assert not errors,errors
        except BaseException:
            baseline.screenshot(page,"V5-failure")
            print("Page errors:",errors)
            raise
        finally:
            browser.close()

if __name__=="__main__":
    baseline.exercise=exercise
    baseline.main()
    print("V5 public synthetic problem-card UI PASS; not real AutoTest.")
