"""Real fixed-snapshot draft generation tests, no browser/target/model execution."""
from __future__ import annotations

import copy
import hashlib

from shipready import v2_projects
from shipready.v2_cases import list_cases, create_case
from shipready.v2_project_profile import get_project_profile
from shipready.v62_features import extract_functional_points
from shipready.v62_cases import generate_ui_drafts

HTML = '<input data-testid="amount" type="text"><button type="button" data-testid="apply">Apply</button><output data-testid="label">WRONG OBSERVED VALUE</output>'
TEXT = '\n'.join([
    '打开页面时，应显示 [test_id:label] 文本“Not applied”。',
    '当在 [test_id:amount] 输入“17”，并点击 [test_id:apply] 时，应显示 [test_id:label] 文本“Accepted”。',
    '当在 [test_id:amount] 输入“”时，应显示 [test_id:label] 文本“Empty”。',
    '当点击 [test_id:absent] 时，应显示 [test_id:label] 文本“Pending”。',
    '当输入不合法时，应正确提示。',
])


def _sha(text): return hashlib.sha256(text.encode('utf-8')).hexdigest()


def fixture(tmp_path, monkeypatch, html=HTML, text=TEXT):
    monkeypatch.setenv('SHIPREADY_DATA_DIR',str(tmp_path/'store'))
    p=v2_projects.create_revision({'name':'Draft example','mode':'static','files':[{'path':'index.html','content':html}]})
    profile=get_project_profile(p['project_id'],p['revision'])
    ref={'document_id':'doc_'+'1'*32,'version':1,'segment_id':'s0001','document_sha256':_sha(text),'text_sha256':_sha(text)}
    segment={'reference':ref,'source':{'document_ref':ref,'text':text}}
    result=extract_functional_points([segment],profile=profile,manifest={row['path']:row['sha256'] for row in p['files']})
    return result['points'],p,profile


def test_real_profile_and_doc_generation(tmp_path,monkeypatch):
    points,p,profile=fixture(tmp_path,monkeypatch)
    result=generate_ui_drafts(points,p,profile)
    assert result['counts']=={'total':5,'drafts':3,'pending':2,'omitted':0},result
    cases=result['drafts']
    assert [x['definition']['assertions'][0]['expected'] for x in cases]==['Not applied','Accepted','Empty']
    assert [x['category'] for x in cases]==['NORMAL','NORMAL','EMPTY_INVALID']
    assert [s['action'] for s in cases[1]['definition']['steps']]==['open','fill','click']
    assert cases[2]['definition']['steps'][1]['value']==''
    assert all(x['requires_approval'] and x['definition']['oracle_source']['document_ref']==points[i]['doc_ref'] for i,x in enumerate(cases))
    assert all(x['source_sha256']==p['files'][0]['sha256'] for c in cases for x in c['locator_refs'])
    assert not list_cases(p['project_id'])
    draft=create_case(cases[1]['definition'])
    assert draft['review_state']=='draft'
    assert result['model_calls']==0 and result['target_execution'] is False
    assert 'WRONG OBSERVED VALUE' not in str(result)


def test_duplicate_and_native_submit_pending(tmp_path,monkeypatch):
    html='<form><button data-testid="apply">Apply</button><output data-testid="label">here</output><input data-testid="amount"><input data-testid="amount"></form>'
    points,p,profile=fixture(tmp_path,monkeypatch,html)
    result=generate_ui_drafts(points,p,profile)
    assert result['counts']['drafts']==1
    assert any('唯一' in x['reason'] for x in result['pending'])
    native_points,p,profile=fixture(tmp_path,monkeypatch,HTML.replace('type="button"','type="submit"'))
    result=generate_ui_drafts(native_points,p,profile)
    assert result['counts']['drafts']==2
    assert any('非原生提交' in x['reason'] for x in result['pending'])


def test_mutated_expected_and_wrong_scope_never_compile(tmp_path,monkeypatch):
    points,p,profile=fixture(tmp_path,monkeypatch)
    changed=copy.deepcopy(points)
    changed[0]['ui_contract']['assertion']['expected']='WRONG OBSERVED VALUE'
    changed[1]['source']['text']+=' forged'
    changed[2]['span_end']+=1
    result=generate_ui_drafts(changed,p,profile)
    assert not result['drafts']
    assert len(result['pending'])==5
    changed_profile=copy.deepcopy(profile);changed_profile['revision']='other-revision'
    assert not generate_ui_drafts(points,p,changed_profile)['drafts']
    changed_profile=copy.deepcopy(profile)
    changed_profile['controls']=[{**x,'source_sha256':'0'*64} for x in profile['controls']]
    assert not generate_ui_drafts(points,p,changed_profile)['drafts']


def test_wrong_project_mode_pending(tmp_path,monkeypatch):
    points,p,profile=fixture(tmp_path,monkeypatch)
    for change in ({'mode':'source'},{'source_binding':'unverified'},{'can_run':False}):
        assert not generate_ui_drafts(points,{**p,**change},profile)['drafts']

def test_same_line_duplicate_literals_not_profile_unique(tmp_path,monkeypatch):
    html='<button type="button" data-testid="apply">A</button><button type="button" data-testid="apply">B</button><output data-testid="label">ready</output><span data-testid="label">duplicate outside profile inventory</span><input data-testid="amount">'
    points,p,profile=fixture(tmp_path,monkeypatch,html)
    # Reproduce an inventory that has collapsed duplicate rows even if the
    # particular parser version happens to retain both in this fixture.
    unique = {row['test_id']:row for row in profile['controls']}
    profile = {**profile,'controls':list(unique.values())}
    assert len([r for r in profile['controls'] if r['test_id']=='apply'])==1
    assert len([r for r in profile['controls'] if r['test_id']=='label'])==1  # non-control duplicate
    result=generate_ui_drafts(points,p,profile)
    assert not result['drafts']
    assert any('唯一' in row['reason'] for row in result['pending'])

def _stored_draft(tmp_path,monkeypatch):
    import base64
    from shipready.knowledge_documents import import_documents
    from shipready.v62_features import get_functional_points
    monkeypatch.setenv('SHIPREADY_DATA_DIR',str(tmp_path/'persisted'))
    p=v2_projects.create_revision({'name':'Versioned document example','mode':'static','files':[{'path':'index.html','content':HTML}]})
    text='打开页面时，应显示 [test_id:label] 文本“Not applied”。'
    f={'filename':'rules.txt','content_base64':base64.b64encode(text.encode('utf-8')).decode('ascii')}
    doc=import_documents(p['project_id'],{'revision':p['revision'],'files':[f]})['documents'][0]
    pts=get_functional_points(p['project_id'],p['revision'],doc['document_id'],doc['version'])['points']
    result=generate_ui_drafts(pts,p,get_project_profile(p['project_id'],p['revision']))
    assert len(result['drafts'])==1,result
    return p,doc,f,result['drafts'][0]['definition']


def test_actual_document_draft_approve_then_queue_guard(tmp_path,monkeypatch):
    import asyncio
    from pytest import raises
    from fastapi import HTTPException
    from shipready import v2_runs
    from shipready.v2_cases import case_approve
    from shipready.knowledge_documents import import_documents
    p,doc,f,definition=_stored_draft(tmp_path,monkeypatch)
    case=create_case(definition)
    approved=case_approve(case['case_id'],{'case_version':case['case_version']})
    assert approved['review_state']=='approved'
    called=[]
    async def no_target(run_id, project, cases, capacity):
        called.append(run_id)  # deliberate harness stub; no real target execution
    monkeypatch.setattr(v2_runs,'_execute',no_target)
    async def queue():
        record=await v2_runs.create_run(p['project_id'],p['revision'],[case['case_id']],{case['case_id']:case['case_version']})
        await asyncio.sleep(0)
        return record
    run=asyncio.run(queue())
    assert run['status']=='QUEUED' and called==[run['run_id']]
    v2_runs._recheck_frozen_run(run['run_id'],p,[approved])
    # New current doc version invalidates approved draft and already queued run.
    revised={**f,'document_id':doc['document_id'],'base_version':doc['version']}
    updated=import_documents(p['project_id'],{'revision':p['revision'],'files':[revised]})['documents'][0]
    assert updated['version']==2
    with raises(HTTPException) as stale:
        asyncio.run(queue())
    assert stale.value.status_code==409 and stale.value.detail['code']=='DOCUMENT_VERSION_STALE'
    with raises(HTTPException) as late:
        v2_runs._recheck_frozen_run(run['run_id'],p,[approved])
    assert late.value.status_code==409
    assert called==[run['run_id']]


def test_actual_document_draft_tamper_stale_approval_wrong_target(tmp_path,monkeypatch):
    import asyncio
    from pytest import raises
    from fastapi import HTTPException
    from shipready import v2_runs
    from shipready.v2_cases import case_approve
    from shipready.knowledge_documents import import_documents
    p,doc,f,definition=_stored_draft(tmp_path,monkeypatch)
    broken=copy.deepcopy(definition);broken['assertions'][0]['expected']='Convenient runtime actual'
    bad=create_case(broken)
    with raises(HTTPException) as forged:
        case_approve(bad['case_id'],{'case_version':1})
    assert forged.value.status_code==409 and forged.value.detail['code']=='V62_DOCUMENT_DRAFT_CHANGED'
    valid=create_case(definition)
    case_approve(valid['case_id'],{'case_version':1})
    revised_proj=v2_projects.create_revision({'name':p['name'],'mode':'static','files':[{'path':'index.html','content':HTML+'<p>new</p>'}],'parent_revision':p['revision']},p['project_id'])
    async def wrong():
        return await v2_runs.create_run(p['project_id'],revised_proj['revision'],[valid['case_id']],{valid['case_id']:1})
    with raises(HTTPException) as mismatch:
        asyncio.run(wrong())
    assert mismatch.value.detail['code']=='V62_DOCUMENT_TARGET_STALE'
    late=create_case(definition)
    import_documents(p['project_id'],{'revision':p['revision'],'files':[{**f,'document_id':doc['document_id'],'base_version':doc['version']}]})
    with raises(HTTPException) as stale:
        case_approve(late['case_id'],{'case_version':1})
    assert stale.value.detail['code']=='DOCUMENT_VERSION_STALE'


def test_assertion_only_normal_literal_display_element(tmp_path,monkeypatch):
    html='<p data-testid="banner">untrusted runtime actual</p>\n<div data-testid="message">different actual</div>'
    text='打开页面时，[test_id:banner] 应可见。\n打开页面时，应显示 [test_id:message] 文本“Expected from requirement”。\n当点击 [test_id:banner] 时，应显示 [test_id:message] 文本“Not an interactive control”。'
    points,p,profile=fixture(tmp_path,monkeypatch,html,text)
    assert not profile['controls']
    result=generate_ui_drafts(points,p,profile)
    assert result['counts']['drafts']==2,result
    visible,text=result['drafts']
    assert visible['definition']['assertions'][0]['expected'] is True
    assert text['definition']['assertions'][0]['expected']=='Expected from requirement'
    assert visible['locator_refs'][0]['tag']=='p' and visible['locator_refs'][0]['line']==1
    assert text['locator_refs'][0]['tag']=='div' and text['locator_refs'][0]['line']==2
    assert visible['locator_refs'][0]['source_sha256']==p['files'][0]['sha256']
    assert all(x['requires_approval'] for x in result['drafts'])
    assert len(result['pending'])==1
    assert 'untrusted runtime actual' not in str(result)


def test_nonvisual_duplicate_and_sensitive_display_rejected(tmp_path,monkeypatch):
    html='<p data-testid="duplicate">one</p><span data-testid="duplicate">two</span><template><p data-testid="in-template">inert</p></template><script data-testid="metadata"></script><meta data-testid="meta"><p hidden data-testid="hidden">no</p><div inert><p data-testid="nested">no</p></div><p data-testid="access-token">private</p><p data-testid="double-attribute" data-testid="alternate">bad</p><p data-testid="collision">display</p><style data-testid="collision"></style><template/><p data-testid="malformed-template">blocked</p>'
    ids=['duplicate','in-template','metadata','meta','hidden','nested','access-token','double-attribute','alternate','collision','malformed-template']
    text='\n'.join('打开页面时，[test_id:'+i+'] 应可见。' for i in ids)
    points,p,profile=fixture(tmp_path,monkeypatch,html,text)
    result=generate_ui_drafts(points,p,profile)
    assert result['counts']['drafts']==0,result
    assert result['counts']['pending']==len(ids)
