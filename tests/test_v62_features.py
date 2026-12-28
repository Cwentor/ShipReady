"""Functional point extraction: immutable document provenance, honest drafts."""
from __future__ import annotations
import base64
from hashlib import sha256
from copy import deepcopy
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from shipready import v62_features as f
from shipready import v2_projects,knowledge_documents as kd


def synthetic(text, seq=1):
    ref={"document_id":"doc_"+"a"*32,"version":1,"segment_id":f"s{seq:04d}","document_sha256":"b"*64,
         "text_sha256":sha256(text.encode()).hexdigest()}
    source={"document":"spec.md","paragraph":"section","text":text,"format":"markdown","document_ref":ref}
    return {"reference":ref,"source":source}


def test_exact_spans_and_explicit_contracts():
    text='''# Requirements
- 当点击 [test_id:save] 时，应显示 [test_id:message] 文本“已保存”。
当在 [test_id:input] 输入“”时，[test_id:message] 应显示文本“请输入”。
当在 [test_id:input] 输入“  two；three  ”，并点击 [test_id:save] 时，应显示 [test_id:message] 文本“ok”。
打开页面时，应显示 [test_id:message] 文本“Ready”。
当点击 [test_id:save] 时，[test_id:panel] 应可见。
系统应合理处理异常。
当用户关闭窗口时，应保存数据。
'''
    out=f.extract_functional_points([synthetic(text)])
    assert out['counts']['clauses']==7
    assert out['counts']['ui_contract_ready']==5
    assert out['counts']['draft_explicit']==6
    assert out['counts']['needs_review']==1
    pts=out['points']
    assert len({p['point_id'] for p in pts})==7
    for p in pts:
        assert text[p['span_start']:p['span_end']]==p['text']
        assert sha256(p['text'].encode()).hexdigest()==p['span_sha256']
        assert p['doc_ref']==p['source']['document_ref'] and not p['runtime_verified']
    assert pts[1]['ui_contract']['actions'][0]['value']==''
    assert pts[1]['ui_contract']['category']=='EMPTY_INVALID'
    assert pts[2]['ui_contract']['actions'][0]['value']=='  two；three  '
    assert len(pts[2]['ui_contract']['actions'])==2
    assert pts[3]['action_kind']=='open' and pts[3]['ui_contract']['actions']==[]
    assert pts[4]['ui_contract']['assertion']['expected'] is True
    assert pts[5]['review_status']=='NEEDS_REVIEW' and pts[5]['ui_contract'] is None
    assert pts[6]['review_status']=='DRAFT_EXPLICIT' and pts[6]['ui_contract'] is None
    assert out['coverage']['business_coverage'] is None
    assert out==f.extract_functional_points([synthetic(text)])


def test_exact_conflict_not_accepted():
    a='当点击 [test_id:send] 时，应显示 [test_id:message] 文本“done”。'
    b='当点击 [test_id:send] 时，应显示 [test_id:message] 文本“error”。'
    out=f.extract_functional_points([synthetic(a),synthetic(b,2)])
    assert out['counts']['needs_review']==2 and out['counts']['ui_contract_ready']==0
    for p in out['points']:
        assert p['ui_contract'] is None
        assert 'CONFLICTING_EXACT_EXPECTATIONS' in p['issues']


def test_fence_and_invalid_contract_fail_closed():
    clause='当点击 [test_id:send] 时，应显示 [test_id:message] 文本“done”。'
    text='```text\n'+clause+'\n~~~\n'+clause+'\n```\n当点击 [test_id:send] 时，应显示 [test_id:message] 文本“[test_id:fake]”。'
    out=f.extract_functional_points([synthetic(text)])
    assert out['counts']['clauses']==1 and out['counts']['ui_contract_ready']==0
    assert out['points'][0]['review_status']=='NEEDS_REVIEW'


def test_budget_does_not_allow_hidden_conflict(monkeypatch):
    monkeypatch.setattr(f,'MAX_POINTS',1)
    text='当点击 [test_id:send] 时，应显示 [test_id:message] 文本“done”。\n系统应合理处理异常。'
    out=f.extract_functional_points([synthetic(text)])
    assert out['counts']['limit_omitted']==1 and out['counts']['ui_contract_ready']==0
    assert 'INCOMPLETE_INVENTORY_CONFLICT_UNCHECKED' in out['points'][0]['issues']


def test_document_digest_rejected():
    row=synthetic('当用户关闭窗口时，应保存数据。')
    row['source']['text']+='tampered'
    with pytest.raises(HTTPException) as err:f.extract_functional_points([row])
    assert err.value.status_code==409


def test_actual_snapshot_doc_provenance_and_candidates(tmp_path,monkeypatch):
    monkeypatch.setenv('SHIPREADY_DATA_DIR',str(tmp_path/'isolated'))
    html='''<!doctype html><html><body>
<button data-testid="save">Save</button>
<output data-testid="message">not the document expectation</output>
<button data-testid="double">1</button><button data-testid="double">2</button>
</body></html>'''
    meta=v2_projects.create_revision({'name':'Functional fixture','mode':'static','entry':'index.html',
                                      'files':[{'path':'index.html','content':html}]})
    project,revision=meta['project_id'],meta['revision']
    document='当点击 [test_id:save] 时，应显示 [test_id:message] 文本“独立预期”。\n当点击 [test_id:double] 时，应显示 [test_id:missing] 文本“unknown”。'
    def upload(content, extra=None):
        row={'filename':'functional.md','content_base64':base64.b64encode(content.encode()).decode(),**(extra or {})}
        return kd.import_documents(project,{'revision':revision,'files':[row]})['documents'][0]
    doc=upload(document)
    result=f.get_functional_points(project,revision,doc['document_id'],doc['version'])
    assert (result['project_id'],result['revision'],result['content_digest'])==(project,revision,meta['content_digest'])
    assert result['model_calls']==0 and result['target_execution'] is False
    a,b=result['points']
    assert a['ui_contract']['assertion']['expected']=='独立预期'
    assert all(r['source_sha256']==sha256(html.encode()).hexdigest() for r in a['source_candidates'])
    assert {r['status'] for r in a['source_candidates']}=={'EXACT_LITERAL_CANDIDATE'}
    assert {r['status'] for r in b['source_candidates']}=={'AMBIGUOUS','NOT_FOUND_IN_STATIC_INVENTORY'}
    old=doc['document_id'],doc['version'];upload(document+'\n新的不明条款。',{'document_id':old[0],'base_version':old[1]})
    with pytest.raises(HTTPException) as err:f.get_functional_points(project,revision,*old)
    assert err.value.status_code==409
    app=FastAPI();app.include_router(f.router)
    client=TestClient(app)
    r=client.get(f'/api/v6/projects/{project}/revisions/{revision}/functional-points?version=1&version=2')
    assert r.status_code==422

def test_natural_capability_without_fabricated_oracle():
    text='用户可以按状态筛选订单。\n系统应支持导出列表。\n系统应合理处理异常。'
    out=f.extract_functional_points([synthetic(text)])
    assert out['counts']['draft_explicit']==2 and out['counts']['needs_review']==1
    assert all(p['expected_text'] is None and p['ui_contract'] is None for p in out['points'])
    assert 'NO_EXPLICIT_EXPECTED_RESULT' in out['points'][0]['issues']