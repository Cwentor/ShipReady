"""Actual workbench Chromium UI import, search, source location and draft-only flow."""
from __future__ import annotations
import asyncio,io,os,tempfile,zipfile
from reportlab.pdfgen import canvas
from pathlib import Path
import httpx
from playwright.async_api import async_playwright,expect
from qa.scenario_ui_smoke import live
from shipready.api import create_app

def tiny_docx():
    b=io.BytesIO()
    with zipfile.ZipFile(b,'w') as z:
        z.writestr('[Content_Types].xml','<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        z.writestr('word/document.xml','<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Reviewer exception.</w:t></w:r></w:p></w:body></w:document>')
    return b.getvalue()

def tiny_pdf():
    b=io.BytesIO();c=canvas.Canvas(b);c.drawString(60,740,'Independent PDF text.');c.showPage();c.save();return b.getvalue()

async def exercise(origin):
    async with async_playwright() as pw:
        exe=os.getenv('SHIPREADY_CHROMIUM_EXECUTABLE')
        browser=await pw.chromium.launch(chromium_sandbox=True,headless=True,args=['--disable-background-networking'],**({'executable_path':exe} if exe else {}))
        try:
            context=await browser.new_context(viewport={'width':1100,'height':900},service_workers='block')
            async def restrict(route):
                if route.request.url.startswith(origin+'/'):await route.continue_()
                else:await route.abort()
            await context.route('**/*',restrict)
            page=await context.new_page();errors=[]
            page.on('pageerror',lambda e:errors.append(str(e)))
            await page.goto(origin+'/?workspace=v2')
            await page.get_by_role('button',name='05 业务规则与覆盖').click()
            panel=page.get_by_role('region',name='项目知识文档')
            await expect(panel.get_by_text('无文档也可以探索',exact=False)).to_be_visible()
            await panel.get_by_label('批量导入文档').set_input_files([
                {'name':'quota.txt','mimeType':'text/plain','buffer':b'Maximum 17 items unless approval.'},
                {'name':'roles.md','mimeType':'text/markdown','buffer':b'# Roles\n\nReviewer cannot delete records.'},
                {'name':'notes.docx','mimeType':'application/vnd.openxmlformats-officedocument.wordprocessingml.document','buffer':tiny_docx()},
                {'name':'notes.pdf','mimeType':'application/pdf','buffer':tiny_pdf()}])
            await panel.get_by_role('button',name='导入并提取原文').click()
            await expect(panel.get_by_text('已在本项目保存 4 个固定文档版本',exact=False)).to_be_visible()
            await panel.get_by_placeholder('输入业务关键词').fill('Independent PDF text')
            await panel.get_by_role('button',name='搜索原文').click()
            await expect(panel.get_by_text('第 1 页',exact=False)).to_be_visible()
            await panel.get_by_placeholder('输入业务关键词').fill('Reviewer exception')
            await panel.get_by_role('button',name='搜索原文').click()
            await expect(panel.get_by_text('notes.docx · 段落 1',exact=False)).to_be_visible()
            await panel.get_by_placeholder('输入业务关键词').fill('Maximum')
            await panel.get_by_role('button',name='搜索原文').click()
            await expect(panel.get_by_text('当前版本本地匹配 1 条原文。')).to_be_visible()
            await expect(panel.get_by_text('Maximum 17 items unless approval.',exact=True)).to_be_visible()
            await panel.get_by_role('checkbox',name='选为规则草稿').check()
            await panel.get_by_label('人工确认独立预期（可空，待后审）').fill('Approved quota is 17, unless explicit approval.')
            await panel.get_by_label('适用范围').fill('Synthetic isolated fixture')
            await panel.get_by_role('checkbox',name='BOUNDARY_AT：17',exact=False).check()
            await panel.get_by_role('checkbox',name='EXCEPTION：',exact=False).check()
            await panel.get_by_role('button',name='确认保存 1 条规则及关联用例草稿（不批准）').click()
            await expect(panel.get_by_text('已创建 1 条规则草稿、2 条未批准的关联用例草稿',exact=False)).to_be_visible()
            await page.get_by_role('button',name='定位固定版本原文').click()
            await expect(panel.get_by_role('article',name='原文定位')).to_be_visible()
            await expect(panel.get_by_text('Maximum 17 items unless approval.',exact=True)).to_be_visible()
            await panel.get_by_label('导入方式').select_option(label='修订 quota.txt v1')
            await panel.get_by_label('批量导入文档').set_input_files({'name':'quota.txt','mimeType':'text/plain','buffer':b'Maximum 19 items.'})
            await panel.get_by_role('button',name='导入并提取原文').click()
            await expect(panel.get_by_text('旧版影响用例 2 条',exact=False)).to_be_visible()
            await expect(page.get_by_text('文档版本已替代',exact=False)).to_be_visible()
            assert not errors,errors
            screenshot=os.getenv('SHIPREADY_KNOWLEDGE_UI_SCREENSHOT')
            if screenshot:await page.screenshot(path=screenshot,full_page=True)
        finally:await browser.close()

def main():
    with tempfile.TemporaryDirectory(prefix='sr-v5-knowledge-ui-') as tmp, live(create_app(data_dir=Path(tmp))) as origin, httpx.Client(base_url=origin,trust_env=False,timeout=8) as c:
        p=c.post('/api/v2/projects/import',json={'name':'V5 knowledge UI isolated fixture','mode':'static','files':[{'path':'index.html','content':'<!doctype html><p>fixture</p>'}]}).json()
        asyncio.run(exercise(origin))
        cases=c.get('/api/v2/cases',params={'project_id':p['project_id']}).json()
        assert len(cases)==2 and all(r['review_state']=='draft' and r['assertions']==[] for r in cases),cases
        assert c.get('/api/v2/runs',params={'project_id':p['project_id']}).json()==[]
    print('PASS: real sandboxed Chromium upload/search/citation/draft/version-impact, two draft cases, zero runs')

if __name__=='__main__':main()
