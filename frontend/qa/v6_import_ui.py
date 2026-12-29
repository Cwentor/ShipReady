"""Real V6 dialog + V2 import integration. Synthetic files, private temp DB.
No application launches, network targets or model calls. Drag is a browser
DataTransfer event with a synthetic File, not a claim of physical OS drag.
"""
from __future__ import annotations
import io,json,os,secrets,tempfile,zipfile
from pathlib import Path
from playwright.sync_api import sync_playwright,expect
from qa.scenario_ui_smoke import live
from shipready.api import create_app
from v6_login_issue_ui import launch,browser_context,capture

def archive(files):
    result=io.BytesIO()
    with zipfile.ZipFile(result,'w',zipfile.ZIP_DEFLATED) as z:
        for path,value in files:z.writestr(path,value)
    return result.getvalue()

def exercise(browser,origin,root):
    c=browser_context(browser,origin);p=c.new_page();posts=[];errors=[]
    p.on('pageerror',lambda e:errors.append(str(e)))
    def request(req):
        if req.method=='POST':posts.append((req.url,req.post_data))
    p.on('request',request)
    def imports():
        return [x for x in posts if x[0].endswith('/projects/import') or x[0].endswith('/revisions')]
    def preflights():return [x for x in posts if x[0].endswith('/import-preflight')]
    def projects():
        r=p.request.get(origin+'/api/v2/projects');assert r.ok,r.status
        return r.json()
    def dialog():return p.get_by_role('dialog',name='导入项目 / 新版本')
    def open_import():
        p.get_by_role('button',name='导入项目 / 新版本',exact=True).click()
        expect(dialog()).to_be_visible()
    def choose(button,files):
        with p.expect_file_chooser() as chooser:dialog().get_by_role('button',name=button,exact=True).click()
        chooser.value.set_files(files)
    def approve(button='确认导入项目'):
        dialog().get_by_role('checkbox',name='确认有权处理',exact=False).check()
        dialog().get_by_role('button',name=button,exact=True).click()
        expect(dialog()).not_to_be_visible(timeout=30000)
        expect(p.get_by_text('已保存只读快照：',exact=False)).to_be_visible(timeout=30000)
    try:
        p.goto(origin)
        p.locator('input[name=username]').fill('local_qa_import')
        p.locator('input[name=password]').fill(secrets.token_hex(18))
        p.get_by_role('button',name='建立账号并登录').click()
        expect(p.get_by_role('heading',name='尚无可审阅项目')).to_be_visible(timeout=20000)
        assert projects()==[]
        open_import()
        # Explicit invalid controls must never reach the import API.
        choose('选择程序 / 源码文件',{'name':'invalid.txt','mimeType':'text/plain','buffer':b'not a program'})
        expect(dialog().get_by_role('alert')).to_contain_text('不支持')
        expect(dialog().get_by_role('button',name='确认导入项目',exact=True)).to_be_disabled()
        choose('选择 ZIP',{'name':'big.zip','mimeType':'application/zip','buffer':b'a'*(24*1024*1024+1)})
        expect(dialog().get_by_role('alert')).to_contain_text('24 MiB')
        expect(dialog().get_by_role('button',name='确认导入项目',exact=True)).to_be_disabled()
        case=root/'collision';case.mkdir()
        (case/'Alpha.js').write_text('const a = 1;');(case/'alpha.js').write_text('const b = 2;')
        choose('选择项目目录',str(case))
        expect(dialog().get_by_role('alert')).to_contain_text('重复文件路径')
        expect(dialog().get_by_role('button',name='确认导入项目',exact=True)).to_be_disabled()
        assert imports()==[] and preflights()==[] and projects()==[]
        # Actual directory selection, sensitive file name preview without contents.
        folder=root/'quality-source';folder.mkdir()
        (folder/'src').mkdir()
        (folder/'src'/'total.js').write_text('export function total(n){return n*7;}')
        (folder/'index.html').write_text('<html><body><p>Fixture</p></body></html>')
        (folder/'.env').write_text('FAKE_QA_SECRET_DO_NOT_SEND_43A57')
        choose('选择项目目录',str(folder))
        preview=dialog().get_by_label('文件选择预览')
        expect(preview).to_contain_text('已选 3 个路径')
        expect(preview).to_contain_text('保留 2 个文件')
        expect(preview).to_contain_text('.env · 忽略内容')
        expect(dialog().get_by_role('button',name='确认导入项目',exact=True)).to_be_disabled()
        assert imports()==[] and preflights()==[] and projects()==[]
        capture(p,'v6-import-directory-preview.png')
        approve()
        assert len(imports())==1
        request_payload=json.loads(imports()[0][1]);assert request_payload['mode']=='source'
        assert {'path':'.env','content':''} in request_payload['files']
        assert 'FAKE_QA_SECRET_DO_NOT_SEND_43A57' not in imports()[0][1]
        original=projects()[0];pid=original['project_id'];baseline=original['revision']
        assert len(original['files'])==2 and not original['can_run']
        expect(p.get_by_label('当前项目')).to_have_value(pid,timeout=30000)
        expect(p.get_by_label('当前目标版本')).to_have_value(baseline,timeout=30000)
        assert len(preflights())==1
        # Duplicate source preflight must stop before an import write, and
        # opening the exact old snapshot creates no new project or revision.
        open_import()
        choose('选择项目目录',str(folder))
        assert len(preflights())==1 and len(imports())==1
        dialog().get_by_role('checkbox',name='确认有权处理',exact=False).check()
        dialog().get_by_role('button',name='确认导入项目',exact=True).click()
        duplicate=dialog().get_by_label('重复导入核对')
        expect(duplicate).to_contain_text('发现相同源码快照',timeout=30000)
        expect(duplicate.get_by_role('heading')).to_be_focused()
        assert not dialog().get_by_label('文件选择预览').count()
        choice=duplicate.get_by_role('button',name='确认仍要再次导入')
        expect(choice).to_be_visible()
        box=choice.bounding_box();assert box['y']>=0 and box['y']+box['height']<=768,box
        assert len(imports())==1 and len(preflights())==2 and len(projects())==1
        capture(p,'v6-import-duplicate-check.png')
        duplicate.get_by_role('button',name='打开已有版本').first.click()
        expect(dialog()).not_to_be_visible(timeout=30000)
        expect(p.get_by_text('已打开已有只读快照：',exact=False)).to_be_visible(timeout=30000)
        expect(p.get_by_label('当前目标版本')).to_have_value(baseline,timeout=30000)
        assert len(imports())==1 and len(projects())==1
        # Actual zip append requires separate affirmative parent selection.
        open_import()
        d=dialog();d.get_by_role('checkbox',name='作为已有项目的新版本',exact=False).check()
        choose('选择 ZIP',{'name':'updated.zip','mimeType':'application/zip','buffer':archive([('src/total.js',b'export function total(n){return n*8;}'),('index.html',b'<p>Fixture V2</p>')])})
        expect(d.get_by_label('文件选择预览')).to_contain_text('内部文件数量未知')
        expect(d.get_by_label('项目名称')).to_have_value(original['name'])
        assert len(imports())==1
        approve('确认追加新版本')
        revised=projects()[0]
        assert revised['project_id']==pid and revised['revision']!=baseline and revised['parent_revision']==baseline
        history=p.request.get(origin+'/api/v2/projects/'+pid+'/revisions').json()
        assert len(history)==2 and history[1]==original
        expect(p.get_by_label('当前目标版本')).to_have_value(revised['revision'],timeout=30000)
        assert len(imports())==2 and len(preflights())==3
        # Duplicate ZIP members are validated on explicit confirmation by the
        # existing server; preview never claims their contents inspected.
        open_import()
        choose('选择 ZIP',{'name':'duplicate.zip','mimeType':'application/zip','buffer':archive([('a.js',b'1'),('a.js',b'2')])})
        expect(dialog().get_by_label('文件选择预览')).to_contain_text('内部文件数量未知')
        assert len(imports())==2
        dialog().get_by_role('checkbox',name='确认有权处理',exact=False).check()
        dialog().get_by_role('button',name='确认导入项目',exact=True).click()
        expect(dialog().get_by_role('alert')).to_be_visible(timeout=30000)
        expect(dialog().get_by_role('button',name='确认导入项目',exact=True)).to_be_disabled()
        assert len(imports())==2 and len(preflights())==4 and len(projects())==1
        dialog().get_by_role('button',name='关闭',exact=True).click()
        expect(p.get_by_role('button',name='导入项目 / 新版本',exact=True)).to_be_enabled(timeout=30000)
        # Browser drop one synthetic program file, only metadata before consent.
        open_import()
        drop=p.get_by_label('文件拖入预览区域')
        drop.evaluate("""node=>{const transfer=new DataTransfer();transfer.items.add(new File(['MZ synthetic test file; never executed'],'sample.exe',{type:'application/octet-stream'}));node.dispatchEvent(new DragEvent('drop',{dataTransfer:transfer,bubbles:true,cancelable:true}));}""")
        expect(dialog().get_by_label('文件选择预览')).to_contain_text('sample.exe')
        expect(dialog().get_by_label('导入用途')).to_have_value('source')
        assert len(imports())==2 and len(preflights())==4
        capture(p,'v6-import-program-preview.png')
        approve()
        assert len(imports())==3 and len(preflights())==5 and len(projects())==2
        program=next(row for row in projects() if row['name']=='sample.exe')
        assert program['mode']=='source' and program['can_run'] is False and program['files'][0]['path']=='sample.exe'
        expect(p.get_by_label('当前项目')).to_have_value(program['project_id'],timeout=30000)
        p.get_by_label('外观').select_option('dark')
        p.reload();expect(p.get_by_label('当前项目')).to_have_value(program['project_id'],timeout=30000)
        expect(p.get_by_label('外观')).to_have_value('dark')
        # Controlled response timing: hold only the selected project's GET
        # revisions, then refresh before the revision scope finishes loading.
        # Never alter a response payload or authorize target execution.
        held=[]
        revision_path=origin+'/api/v2/projects/'+pid+'/revisions'
        def delay_revision(route):
            if route.request.method=='GET' and route.request.url==revision_path and not held:
                held.append(route)
            else:route.continue_()
        p.route(revision_path,delay_revision)
        try:
            expect(p.get_by_label('当前项目')).to_be_enabled(timeout=30000)
            p.get_by_label('当前项目').select_option(pid)
            expect(p.get_by_label('当前项目')).to_have_value(pid)
            expect(p.get_by_label('当前项目')).to_be_disabled()
            p.unroute(revision_path,delay_revision)
            for route in held:
                try:route.abort()
                except Exception:pass
            p.reload()
            expect(p.get_by_label('当前项目')).to_have_value(pid,timeout=30000)
            expect(p.get_by_label('当前项目')).to_be_enabled(timeout=30000)
        finally:
            p.unroute(revision_path,delay_revision)
        p.get_by_label('外观').select_option('light')
        assert p.evaluate("Object.keys(localStorage).every(k=>k.startsWith('shipready:v6:'))")
        assert p.evaluate("Object.values(localStorage).every(value=>!value.includes('FAKE_QA_SECRET_DO_NOT_SEND')&&!value.includes('local_qa_import'))")
        # Exercise return-to-selection and affirmative duplicate import.
        # No new project is created by the preview or by going back.
        open_import();choose('选择项目目录',str(folder))
        dialog().get_by_role('checkbox',name='确认有权处理',exact=False).check()
        dialog().get_by_role('button',name='确认导入项目',exact=True).click()
        duplicate=dialog().get_by_label('重复导入核对')
        expect(duplicate).to_be_visible(timeout=30000)
        assert len(imports())==3 and len(preflights())==6
        duplicate.get_by_role('button',name='返回重新选择').click()
        expect(dialog().get_by_role('button',name='选择项目目录')).to_be_focused()
        expect(dialog().get_by_role('button',name='确认导入项目',exact=True)).to_be_disabled()
        assert len(imports())==3 and len(projects())==2
        choose('选择项目目录',str(folder))
        dialog().get_by_role('checkbox',name='确认有权处理',exact=False).check()
        dialog().get_by_role('button',name='确认导入项目',exact=True).click()
        expect(duplicate).to_be_visible(timeout=30000)
        assert len(preflights())==7 and len(imports())==3 and len(projects())==2
        duplicate.get_by_role('button',name='确认仍要再次导入').click()
        expect(dialog()).not_to_be_visible(timeout=30000)
        expect(p.get_by_text('已保存只读快照：',exact=False)).to_be_visible(timeout=30000)
        assert len(imports())==4 and len(projects())==3
        assert next(x for x in projects() if x['project_id']==pid)['revision']==revised['revision']
        # No run/model/service creation by import.
        assert not any('/analysis' in url or url.endswith('/runs') for url,_ in posts),[(u, None) for u,_ in posts]
        assert not errors,errors
        print('PASS V6 actual import: invalid/oversize/duplicate preview, no pre-consent uploads, local directory exclusions, ZIP immutable append, duplicate ZIP rejection, actual browser DataTransfer single file, program static-only, returned scope selected; 4 explicitly authorized imports, duplicate open/back without writing plus explicit reimport, 1 ZIP rejected at read-only preflight, zero run/model calls')
    except BaseException:
        capture(p,'v6-import-failure.png')
        raise
    finally:c.close()

def main():
    with sync_playwright() as pw:
        browser=launch(pw)
        try:
            with tempfile.TemporaryDirectory(prefix='sr-v6-import-ui-') as tmp:
                root=Path(tmp);data=root/'private-data';data.mkdir()
                with live(create_app(data_dir=data,auth_mode='personal')) as origin:exercise(browser,origin,root)
        finally:browser.close()
if __name__=='__main__':main()
