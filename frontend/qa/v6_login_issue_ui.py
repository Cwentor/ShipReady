"""V6 actual backend/browser smoke: isolated personal and demo stores only.
Run from a complete V6 source checkout with built frontend and pinned Chromium.
No real credentials, model dispatch, or target source modifications.
"""
from __future__ import annotations
import os,secrets,tempfile
from pathlib import Path
from playwright.sync_api import sync_playwright,expect
from qa.scenario_ui_smoke import live
from shipready.api import create_app

def launch(pw):
    exe=os.getenv('SHIPREADY_CHROMIUM_EXECUTABLE')
    return pw.chromium.launch(chromium_sandbox=True,headless=True,args=['--disable-background-networking'],
        **({'executable_path':exe} if exe else {}))

def browser_context(browser,origin,width=1366,height=768):
    c=browser.new_context(viewport={'width':width,'height':height},service_workers='block')
    c.route('**/*',lambda route:route.continue_() if route.request.url.startswith(origin+'/') else route.abort())
    return c

def capture(page,name):
    target=os.getenv('SHIPREADY_V6_UI_EVIDENCE')
    if target:
        Path(target).mkdir(parents=True,exist_ok=True)
        page.screenshot(path=Path(target)/name)

def http_activity(page):
    seen=[]
    page.on('request',lambda r:seen.append((r.method,r.url.split('?',1)[0])))
    return seen

def personal(browser,origin):
    username='qa_local_user'
    # Only an ephemeral synthetic password, never logged or captured.
    password=secrets.token_hex(18)
    c=browser_context(browser,origin);page=c.new_page();seen=http_activity(page);errors=[]
    page.on('pageerror',lambda e:errors.append(str(e)))
    try:
        page.goto(origin)
        expect(page.get_by_role('heading',name='建立本机个人账号')).to_be_visible()
        assert page.locator('form').get_attribute('autocomplete')=='on'
        assert page.locator('input[name=username]').get_attribute('autocomplete')=='username'
        assert page.locator('input[name=password]').get_attribute('autocomplete')=='new-password'
        assert page.locator('input[name=password]').get_attribute('type')=='password'
        assert page.locator('input[name=password]').input_value()==''
        assert 'demo.viewer' not in page.content() and 'demo-only' not in page.content()
        assert not any(url.endswith('/api/v2/projects') for _,url in seen),seen
        capture(page,'v6-01-personal-blank-setup.png')
        page.locator('input[name=username]').fill(username);page.locator('input[name=password]').fill(password)
        def retained_fields():
            # Never put credential values in a failed assertion/log.
            lengths=page.locator('form').evaluate("form=>[form.elements.username.value.length,form.elements.password.value.length,form.checkValidity()]")
            assert lengths==[len(username),len(password),True],lengths
        remembered=page.get_by_role('checkbox',name='在这台电脑记住我')
        remembered.check();retained_fields()
        remembered.uncheck();retained_fields()
        page.get_by_role('button',name='忘记本机已保存身份').click();retained_fields()
        page.get_by_role('button',name='忘记本机已保存身份').click();retained_fields()
        remembered.check();retained_fields()
        page.get_by_role('button',name='建立账号并登录').click()
        expect(page.get_by_role('main',name='问题审阅工作台')).to_be_visible(timeout=20000)
        assert sum(m=='POST' and url.endswith('/api/v6/auth/setup') for m,url in seen)==1
        assert page.request.get(origin+'/api/v6/auth/session').json()['authenticated'] is True
        assert any(cookie['httpOnly'] and cookie['expires']>0 for cookie in c.cookies()),'persistent session cookie not found'
        assert page.request.get(origin+'/api/v2/projects').status==200
        page.reload();expect(page.get_by_role('main',name='问题审阅工作台')).to_be_visible(timeout=15000)
        page.get_by_role('button',name='退出 / 切换账号').click()
        expect(page.get_by_role('heading',name='打开验收工作台')).to_be_visible(timeout=15000)
        assert page.locator('form').get_attribute('autocomplete')=='on'
        assert page.locator('input[name=password]').get_attribute('autocomplete')=='current-password'
        assert page.request.get(origin+'/api/v2/projects').status==401
        page.locator('input[name=username]').fill(username);page.locator('input[name=password]').fill('invalid-once-not-a-real-password')
        page.get_by_role('button',name='登录',exact=True).click()
        expect(page.get_by_role('alert')).to_be_visible(timeout=15000)
        assert sum(m=='POST' and url.endswith('/api/v6/auth/login') for m,url in seen)==1
        assert page.locator('input[name=username]').evaluate('element=>element.value.length')==len(username)
        assert page.locator('input[name=password]').evaluate('element=>element.value.length')==0
        page.locator('input[name=username]').fill(username);page.locator('input[name=password]').fill(password)
        remembered.check();retained_fields();remembered.uncheck();retained_fields()
        page.get_by_role('button',name='忘记本机已保存身份').click();retained_fields()
        page.get_by_role('button',name='登录',exact=True).click()
        expect(page.get_by_role('main',name='问题审阅工作台')).to_be_visible(timeout=15000)
        # Server's single-owner session replacement invalidates the old window.
        other=browser_context(browser,origin);p2=other.new_page()
        try:
            p2.goto(origin);expect(p2.get_by_role('heading',name='打开验收工作台')).to_be_visible()
            p2.locator('input[name=username]').fill(username);p2.locator('input[name=password]').fill(password)
            p2.get_by_role('button',name='登录',exact=True).click()
            expect(p2.get_by_role('main',name='问题审阅工作台')).to_be_visible(timeout=15000)
            page.get_by_role('button',name='刷新记录').click()
            expect(page.get_by_role('heading',name='打开验收工作台')).to_be_visible(timeout=15000)
            assert not page.get_by_role('main',name='问题审阅工作台').count()
        finally:other.close()
        assert not errors,errors
        print('PASS personal setup, native credential fields, explicit submit, reload, logout, wrong password single attempt, cross-window session expiry')
    finally:c.close()

def demo(browser,origin):
    c=browser_context(browser,origin);page=c.new_page();seen=http_activity(page);errors=[]
    page.on('pageerror',lambda e:errors.append(str(e)))
    try:
        page.goto(origin)
        expect(page.get_by_role('heading',name='打开离线演示')).to_be_visible()
        assert page.locator('input[name=username]').input_value()=='demo.viewer'
        assert page.locator('input[name=password]').input_value()=='demo-only'
        assert page.locator('input[name=password]').get_attribute('type')=='password'
        assert page.locator('input[name=password]').get_attribute('readonly') is not None
        assert page.request.get(origin+'/api/v2/projects').status==401
        capture(page,'v6-02-public-demo-login.png')
        page.get_by_role('button',name='进入演示工作台').click()
        expect(page.get_by_role('main',name='问题审阅工作台')).to_be_visible(timeout=20000)
        guide_response=page.request.get(origin+'/api/v6/demo/guide');assert guide_response.status==200,guide_response.status
        guide=guide_response.json();assert guide['model_calls']==0 and guide['auto_apply'] is False
        area=page.get_by_role('region',name='V6 真实问题审阅')
        expect(area).to_be_visible(timeout=30000)
        expect(page.get_by_label('当前项目')).to_have_value(guide['project_id'])
        expect(page.get_by_label('当前目标版本')).to_have_value(guide['baseline_revision'])
        expect(page.get_by_label('当前运行')).to_have_value(guide['baseline_run_id'])
        expect(area.get_by_text(str(guide['before_actual']),exact=True)).to_be_visible(timeout=45000)
        expect(area.get_by_text(str(guide['expected']),exact=True)).to_be_visible()
        expect(area.locator('.sr6-breadcrumb')).to_contain_text(guide['source_path'].split('/')[-1],timeout=45000)
        expect(area.get_by_text('公开合成夹具 · 真实运行对照',exact=True)).to_be_visible()
        expect(area.get_by_test_id('verified-behavior-comparison')).to_be_visible(timeout=45000)
        expect(area.get_by_test_id('verified-behavior-comparison')).to_contain_text(str(guide['after_actual']))
        assert not any(method=='POST' and ('/analysis' in url or url.endswith('/api/v2/runs')) for method,url in seen),seen
        # First-screen density: actual verified source and both authored reference
        # snippets must be readable together in a 1366x768 viewport.
        page.evaluate('window.scrollTo(0,0)')
        density=area.evaluate('''root => {
            const isInViewport=e=>{const r=e.getBoundingClientRect();return r.top>=0&&r.bottom<=innerHeight&&r.width>0&&r.height>0}
            const rows=[...root.querySelectorAll('.sr6-editor-lines .sr6-source-line')]
            const snippets=[...root.querySelectorAll('.v6-recommendations #inspector-suggestion .sr6-diff-row[data-kind=remove],.v6-recommendations #inspector-suggestion .sr6-diff-row[data-kind=add]')].slice(0,2)
            return {sourceLinesVisible:rows.filter(isInViewport).length,sourceTop:rows[0]?.getBoundingClientRect().top,referenceSnippets:snippets.length,referenceSnippetsVisible:snippets.filter(isInViewport).length}
        }''')
        scope_height=page.get_by_role('region',name='项目与版本范围').bounding_box()['height']
        density['scopeHeight']=scope_height
        density['editorPaneTop']=area.locator('.v6-source-panel').bounding_box()['y']
        print('First-screen 1366x768',density,flush=True)
        assert scope_height<=97.5,scope_height
        capture(page,'v6-03-demo-actual-issue-light.png')
        assert density['sourceLinesVisible']>=min(3,area.locator('.sr6-editor-lines .sr6-source-line').count()) and density['sourceLinesVisible']>0 and density['referenceSnippets']==2 and density['referenceSnippetsVisible']==2,density
        # IDE operations are actual accessible controls, not mock toolbar.
        left=area.get_by_role('separator',name='调整左栏宽度')
        old=float(left.get_attribute('aria-valuenow'));left.focus();left.press('ArrowRight')
        assert float(left.get_attribute('aria-valuenow'))>old
        left.dblclick();expect(left).to_have_attribute('aria-valuenow','20')
        right=area.get_by_role('separator',name='调整右栏宽度')
        box=right.bounding_box();p0=float(right.get_attribute('aria-valuenow'))
        page.mouse.move(box['x']+box['width']/2,box['y']+15);page.mouse.down();page.mouse.move(box['x']-30,box['y']+15,steps=5);page.mouse.up()
        assert float(right.get_attribute('aria-valuenow'))>p0
        right.dblclick()
        area.get_by_role('button',name='折叠资源管理器').click()
        expect(area.get_by_role('button',name='展开资源管理器')).to_be_visible()
        area.get_by_role('button',name='展开资源管理器').click()
        area.get_by_role('button',name='专注源码').click()
        expect(area.get_by_role('button',name='恢复三栏')).to_be_visible()
        assert not area.get_by_role('complementary',name='建议、影响与人工判断').is_visible()
        area.get_by_role('button',name='恢复三栏').click()
        feature=area.get_by_role('tab',name='功能树');feature.click()
        expect(area.get_by_role('tabpanel',name='功能树')).to_be_visible()
        expect(area.locator('.v6-feature-tree')).to_be_visible(timeout=20000)
        page.evaluate('window.scrollTo(0,0)');capture(page,'v6-06-feature-tree.png')
        feature.press('ArrowRight');expect(area.get_by_role('tab',name='源码目录')).to_have_attribute('aria-selected','true')
        area.get_by_label('搜索资源').fill('math.js')
        expect(area.get_by_role('tabpanel',name='源码目录')).to_contain_text('math.js')
        area.get_by_role('tab',name='问题列表').click()
        area.get_by_role('tab',name='问题分析').click()
        expect(area.get_by_role('tabpanel',name='问题分析')).to_contain_text('严重程度待评估')
        area.get_by_role('tab',name='影响分析').click()
        expect(area.get_by_role('tabpanel',name='影响分析')).to_be_visible()
        area.get_by_role('tab',name='测试证据').click()
        expect(area.get_by_role('tabpanel',name='测试证据')).to_be_visible()
        # Actual integrated evidence viewer; separately role04 verifies its proof internals.
        expect(area.get_by_role('region',name='测试证据',exact=True)).to_be_visible(timeout=20000)
        expect(area.get_by_role('button',name='放大原始问题截图').first).to_be_visible(timeout=20000)
        area.get_by_role('button',name='放大原始问题截图').first.click()
        expect(area.get_by_role('dialog',name='原始证据截图')).to_be_visible()
        capture(page,'v6-07-evidence-inspector.png')
        area.get_by_role('dialog',name='原始证据截图').press('Escape')
        area.get_by_role('tab',name='修改建议').click()
        # Actual bounded syntax viewer, context/search, and server impact preview.
        code=area.get_by_test_id('v6-code-inspector')
        code.get_by_label('搜索当前源码').fill('return')
        expect(code.locator('.sr6-source-match')).not_to_have_count(0)
        code.get_by_label('搜索当前源码').clear()
        code.get_by_role('button',name='展开上下文').click()
        expect(code.locator('.sr6-editor-lines')).to_contain_text(guide['before'])
        row=code.locator('.sr6-source-line').filter(has_text=guide['before']).first
        exact_before=row.locator('code').text_content()
        assert guide['before'] in exact_before
        exact_after=exact_before.replace(guide['before'],guide['after'],1)
        row.locator('button').click()
        code.get_by_role('button',name='分析修改影响',exact=True).click()
        code.get_by_label('计划修改代码').fill(exact_after)
        expect(code.get_by_test_id('v6-inline-diff').last).to_be_visible()
        code.get_by_test_id('v6-inline-diff').last.scroll_into_view_if_needed()
        capture(page,'v6-09-inline-plan-diff.png')
        code.get_by_role('button',name='分析关联影响',exact=True).click()
        expect(area.get_by_role('tabpanel',name='影响分析')).to_contain_text('计划改动影响预览',timeout=30000)
        graph=area.get_by_role('tabpanel',name='影响分析').get_by_test_id('v6-impact-graph').first
        graph.get_by_role('button',name='关系图',exact=True).click()
        expect(graph.locator('.sr6-graph-node').first).to_be_visible(timeout=15000)
        graph.get_by_role('button',name='放大关系图').click()
        graph.scroll_into_view_if_needed();capture(page,'v6-10-impact-preview-graph.png')
        # Also show independently saved static relationship graph, whose
        # existing direct/indirect paths are distinct from this partial plan.
        saved_graph=area.get_by_role('tabpanel',name='影响分析').get_by_test_id('v6-impact-graph').last
        saved_graph.get_by_role('button',name='关系图',exact=True).click()
        saved_graph.locator('.sr6-graph-title').first.click()
        saved_graph.locator('.sr6-graph-path').first.scroll_into_view_if_needed()
        capture(page,'v6-11-saved-impact-graph.png')
        assert sum(m=='POST' and url.endswith('/impact-preview') for m,url in seen)==1
        source=page.request.get(origin+'/api/v2/projects/'+guide['project_id']+'/revisions/'+guide['baseline_revision']+'/source',params={'path':guide['source_path']})
        assert source.ok and exact_before in source.json()['content'] and exact_after not in source.json()['content']
        area.get_by_role('tab',name='修改建议').click()
        page.set_viewport_size({'width':1920,'height':1080})
        page.evaluate('window.scrollTo(0,0)');capture(page,'v6-08-demo-ide-1920.png')
        page.set_viewport_size({'width':1366,'height':768})
        page.get_by_label('外观').select_option('dark');capture(page,'v6-04-demo-actual-issue-dark.png')
        for width,height in [(1920,1080),(1366,768),(1092,614),(910,512)]:
            page.set_viewport_size({'width':width,'height':height})
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 2'),(width,page.evaluate('document.documentElement.scrollWidth'))
        capture(page,'v6-05-demo-150-effective-width.png')
        page.set_viewport_size({'width':1366,'height':768})
        judgement=area.get_by_role('region',name='人工判断')
        expect(judgement.get_by_label('处理决定')).to_be_visible(timeout=15000)
        judgement.get_by_label('处理决定').select_option('NEEDS_EVIDENCE')
        judgement.get_by_label('本地备注').fill('独立演示复核记录，无个人数据。')
        judgement.get_by_role('button',name='保存判断',exact=True).click()
        expect(judgement.get_by_text('人工判断已保存',exact=False)).to_be_visible(timeout=15000)
        judgement.get_by_role('button',name='查看判断历史').click()
        expect(judgement.get_by_text('独立演示复核记录，无个人数据。',exact=True)).to_be_visible(timeout=15000)
        page.reload();expect(page.get_by_label('当前运行')).to_have_value(guide['baseline_run_id'],timeout=30000)
        expect(judgement.get_by_label('本地备注')).to_have_value('独立演示复核记录，无个人数据。',timeout=45000)
        judgement.get_by_label('本地备注').fill('未保存测试备注')
        page.once('dialog',lambda d:d.dismiss())
        page.get_by_label('当前目标版本').select_option(guide['current_revision'])
        expect(page.get_by_label('当前目标版本')).to_have_value(guide['baseline_revision'])
        page.once('dialog',lambda d:d.accept())
        judgement.get_by_role('button',name='重新读取已保存判断').click()
        expect(judgement.get_by_label('本地备注')).to_have_value('独立演示复核记录，无个人数据。')
        page.once('dialog',lambda d:d.accept())
        page.get_by_role('button',name='重置演示').click()
        expect(judgement.get_by_label('处理决定')).to_have_value('PENDING',timeout=45000)
        expect(judgement.get_by_label('本地备注')).to_have_value('')
        # The demo is read-only; formal write routes stay hidden even with a
        # crafted workspace URL. Legacy/advanced navigation is separately tested.
        for name in ('高级工作台','经典工作台','导入项目 / 新版本','打开按需 AI 分析（需授权）','打开固定版本复测入口'):
            assert not page.get_by_role('button',name=name,exact=True).count(),name
        page.goto(origin+'/?workspace=v2')
        expect(area).to_be_visible(timeout=30000)
        assert not page.get_by_role('navigation',name='验收操作流程').count()
        page.get_by_role('button',name='退出 / 切换账号').click()
        expect(page.get_by_role('heading',name='打开离线演示')).to_be_visible(timeout=15000)
        assert page.request.get(origin+'/api/v2/projects').status==401
        assert not errors,errors
        print('PASS public demo login, exact baseline/issue, real source and verified comparison, judgment persistence/history, dirty-scope cancel, reset, dark/light/responsive, demo write controls hidden, logout; zero model/target-run calls')
    except BaseException:
        capture(page,'v6-demo-failure.png')
        raise
    finally:c.close()

def legacy(browser,origin):
    c=browser_context(browser,origin);page=c.new_page()
    try:
        page.goto(origin);expect(page.get_by_role('button',name='升级工作台')).to_be_visible()
        page.get_by_role('button',name='升级工作台').click()
        expect(page.get_by_role('navigation',name='验收操作流程')).to_be_visible()
        print('PASS direct legacy isolated test mode preserves original workspace selectors')
    finally:c.close()

def main():
    with sync_playwright() as pw:
        browser=launch(pw)
        try:
            for mode,exercise in [('personal',personal),('demo',demo),('legacy',legacy)]:
                with tempfile.TemporaryDirectory(prefix='sr-v6-ui-'+mode+'-') as tmp,live(create_app(data_dir=Path(tmp),auth_mode=mode)) as origin:
                    exercise(browser,origin)
        finally:browser.close()

if __name__=='__main__':main()
