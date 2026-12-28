from __future__ import annotations
import base64
import io
import json
import zipfile
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from reportlab.pdfgen import canvas
from shipready.api import create_app
from shipready.knowledge_document_parser import parse_document,DocumentError
from shipready.oracle_manifest import normalize_contract

W='http://schemas.openxmlformats.org/wordprocessingml/2006/main'

def docx(*,external=False,evil=False):
    b=io.BytesIO()
    with zipfile.ZipFile(b,'w',zipfile.ZIP_DEFLATED) as z:
        z.writestr('[Content_Types].xml','<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        z.writestr('word/document.xml',(b'<!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]>' if evil else b'')+
           f'<w:document xmlns:w="{W}"><w:body><w:p><w:r><w:t>Table policy</w:t></w:r></w:p><w:tbl><w:tr><w:tc><w:p><w:r><w:t>Reviewer cannot delete records.</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>Exception: sandbox only.</w:t></w:r></w:p></w:tc></w:tr></w:tbl></w:body></w:document>'.encode())
        if external:z.writestr('word/_rels/document.xml.rels','<Relationships><Relationship TargetMode="External" Target="https://not-loaded.invalid/"/></Relationships>')
    return b.getvalue()

def pdf(*,blank=False,mixed=False):
    b=io.BytesIO();c=canvas.Canvas(b)
    if not blank:c.drawString(50,780,'Maximum 17 items.')
    else:c.rect(50,730,50,30,fill=1)
    c.showPage()
    if mixed:c.rect(50,730,50,30,fill=1)
    elif not blank:c.drawString(50,780,'Role: observer must not edit.')
    else:c.rect(50,730,50,30,fill=1)
    c.showPage();c.save();return b.getvalue()

def file(name,data,**kw):
    return {'filename':name,'content_base64':base64.b64encode(data).decode(),**kw}

@pytest.fixture
def api(tmp_path):
    with TestClient(create_app(data_dir=tmp_path)) as c:yield c

def project(api,name='Docs'):
    r=api.post('/api/v2/projects/import',json={'name':name,'mode':'static','files':[{'path':'index.html','content':'<!doctype html><p data-testid="out">pass</p>'}]})
    assert r.status_code==201,r.text
    return r.json()

def base(p):return '/api/v2/knowledge/projects/'+p['project_id']

def import_(api,p,files,status=201):
    r=api.post(base(p)+'/documents/import',json={'revision':p['revision'],'files':files})
    assert r.status_code==status,r.text
    return r.json()

def detail(api,p,d):
    r=api.get(base(p)+'/documents/'+d['document_id'],params={'version':d['version']})
    assert r.status_code==200,r.text
    return r.json()

def drafts(api,p,items,status=201):
    r=api.post(base(p)+'/documents/drafts',json={'revision':p['revision'],'items':items})
    assert r.status_code==status,r.text
    return r.json()

def test_all_formats_versioned_citations_and_search(api):
    p=project(api);other=project(api,'Other')
    imported=import_(api,p,[file('a.txt',b'Intro\n\nReviewer can delete records.\n'),file('b.md',b'# Markdown\n\n`code` minimum 3 items.\n'),file('c.docx',docx()),file('d.pdf',pdf())])
    assert imported['model_calls']==0
    all_d=[detail(api,p,d) for d in imported['documents']]
    assert len(all_d)==4
    assert all_d[0]['segments'][1]['source']['paragraph']=='L3-L3'
    assert all_d[1]['segments'][1]['source']['format']=='markdown'
    assert all_d[2]['segments'][1]['locator']=={'kind':'docx_paragraph','paragraph':2,'table':1,'row':1,'cell':1}
    assert all_d[3]['segments'][1]['locator']['page']==2
    assert sum(len(d['segments']) for d in all_d)>=9
    for d in all_d:
        for segment in d['segments']:
            assert segment['reference']==segment['source']['document_ref']
            assert len(segment['reference']['text_sha256'])==64
    found=api.get(base(p)+'/documents/search',params={'revision':p['revision'],'q':'reviewer delete'}).json()
    assert len(found['results'])==2
    assert api.get(base(other)+'/documents/search',params={'revision':other['revision'],'q':'reviewer'}).json()['results']==[]
    assert api.get(base(other)+'/documents/'+all_d[0]['document_id']).status_code==404
    assert drafts(api,other,[{'reference':all_d[0]['segments'][0]['reference']}],409)['code']=='DOCUMENT_REFERENCE_INVALID'

def test_draft_only_conflict_and_immutable_updates(api):
    p=project(api);a,b=import_(api,p,[file('a.txt',b'Reviewer can delete records.'),file('b.txt',b'Reviewer cannot delete records.')])['documents']
    seg=detail(api,p,a)['segments'][0];assert seg['suggestions'][0]['kind']=='ROLE_CONTROL'
    result=drafts(api,p,[{'reference':seg['reference'],'expected':'Authorized reviewer can delete records.','scope':'Synthetic QA only','selected_suggestions':[0]}])['drafts'][0]
    rule=result['requirement'];case=result['case_drafts'][0]
    assert result['conflict_hints'];assert rule['review_state']==case['review_state']=='draft'
    assert case['assertions']==[] and case['steps']==[]
    cid=case['case_id'];rid=rule['requirement_id']
    assert api.post('/api/v2/cases/'+cid+'/approve',json={'case_version':1}).status_code==422
    assert api.post(base(p)+'/requirements/'+rid+'/approve',json={'requirement_version':1}).status_code==409
    r=api.post(base(p)+'/requirements/'+rid+'/revisions',json={'revision':p['revision'],'base_requirement_version':1,'conflicts':[],'document_review':{'roles':['Reviewer'],'conditions':['Synthetic QA only'],'limitations':[],'exceptions':[],'conflict_resolution':'Rule a applies only synthetic QA; rule b applies production.'}})
    assert r.status_code==201,r.text
    approved=api.post(base(p)+'/requirements/'+rid+'/approve',json={'requirement_version':2})
    assert approved.status_code==200,approved.text
    new=import_(api,p,[file('a.txt',b'Reviewer cannot delete records.',document_id=a['document_id'],base_version=1)])['documents'][0]
    assert new['version']==2 and new['affected']['cases'][0]['case_id']==cid
    old=detail(api,p,a);assert old['segments'][0]['source']['text']=='Reviewer can delete records.' and not old['is_latest']
    assert api.get(base(p)+'/requirements/'+rid,params={'requirement_version':2}).json()['document_status']=='STALE'
    assert api.post(base(p)+'/requirements/'+rid+'/approve',json={'requirement_version':2}).status_code==409
    assert drafts(api,p,[{'reference':seg['reference']}],409)['code']=='DOCUMENT_VERSION_STALE'
    assert import_(api,p,[file('a.txt',b'new',document_id=a['document_id'],base_version=1)],409)['code']=='DOCUMENT_VERSION_STALE'

def test_ocr_safe_rejection_and_transactional_batch(api):
    p=project(api)
    docs=import_(api,p,[file('scan.pdf',pdf(blank=True)),file('partial.pdf',pdf(mixed=True))])['documents']
    assert docs[0]['status']=='OCR_REQUIRED' and docs[0]['ocr_required_pages']==[1,2] and docs[0]['segment_count']==0
    assert docs[1]['status']=='PARTIAL_OCR_REQUIRED' and docs[1]['ocr_required_pages']==[2]
    for bad in (docx(external=True),docx(evil=True)):
        assert import_(api,p,[file('good.txt',b'some text'),file('bad.docx',bad)],422)['code']=='DOCUMENT_UNSAFE'
    assert len(api.get(base(p)+'/documents',params={'revision':p['revision']}).json())==2
    assert import_(api,p,[file('bad.txt',b'\x00')],422)['code']=='INVALID_DOCUMENT_TEXT'

def test_exact_source_and_boundary_draft(api):
    p=project(api)
    d=import_(api,p,[file('quota.txt',b'Maximum 17 items unless approval.')])['documents'][0];seg=detail(api,p,d)['segments'][0]
    assert [s['input'] for s in seg['suggestions'][:3]]==['16','17','18']
    assert all(s['expected'] is None for s in seg['suggestions'])
    ref=dict(seg['reference']);ref['text_sha256']='0'*64
    assert drafts(api,p,[{'reference':ref}],409)['code']=='DOCUMENT_REFERENCE_INVALID'
    source={**seg['source'],'text':'invented'}
    r=api.post(base(p)+'/requirements',json={'revision':p['revision'],'title':'forged','source':source,'expected':'x','scope':'x'})
    assert r.status_code==409,r.text
    res=drafts(api,p,[{'reference':seg['reference'],'selected_suggestions':[0,1,2,3]}])['drafts'][0]
    assert len(res['case_drafts'])==4 and res['requirement']['expected'] is None

def test_ordinary_contract_stays_distinct_and_no_public_dispatch():
    raw={'schema':'shipready.oracle-contract/v1','source_kind':'business_invariant','comparator_id':'shipready.ordinary_create','comparator_version':1,'required_evidence':['client_trigger','independent_readback','detail_readback'],'allowed_delay_ms':500,'ordinary_create':{'intent':'create_one','role_ref':'QA01','expected_delta':1,'require_creator_device_case_match':True,'require_detail_refresh_match':True}}
    assert normalize_contract(raw)['ordinary_create']==raw['ordinary_create']
    from fastapi import HTTPException
    with pytest.raises(HTTPException):normalize_contract({**raw,'operation_key':{'same_key':'K'}})
    with pytest.raises(HTTPException):normalize_contract({**raw,'ordinary_create':{**raw['ordinary_create'],'expected_delta':0}})

def test_approved_document_rule_stale_blocks_new_run_preserves_prior_case(api):
    p=project(api)
    d=import_(api,p,[file('display.txt',b'Result must be pass.')])['documents'][0]
    seg=detail(api,p,d)['segments'][0]
    result=drafts(api,p,[{'reference':seg['reference'],'expected':'pass','scope':'Synthetic static fixture'}])['drafts'][0]
    r=result['requirement'];ref=r['reference']
    approve=api.post(base(p)+'/requirements/'+r['requirement_id']+'/approve',json={'requirement_version':1})
    assert approve.status_code==200,approve.text
    case=api.post('/api/v2/cases',json={'project_id':p['project_id'],'title':'static display','requirement_refs':[ref],
          'steps':[{'action':'open'}],'assertions':[{'kind':'text','target':{'test_id':'out'},'expected':'pass'}],
          'oracle_source':{'kind':'document_manual','reference':ref,'description':'Confirmed independent assertion'}})
    assert case.status_code==201,case.text
    cid=case.json()['case_id'];approved=api.post('/api/v2/cases/'+cid+'/approve',json={'case_version':1})
    assert approved.status_code==200,approved.text
    import_(api,p,[file('display.txt',b'Result must be different.',document_id=d['document_id'],base_version=1)])
    stale=api.post('/api/v2/runs',json={'project_id':p['project_id'],'revision':p['revision'],'case_ids':[cid]})
    assert stale.status_code==409,stale.text
    assert api.get('/api/v2/cases/'+cid).json()==approved.json()
    assert api.get('/api/v2/runs',params={'project_id':p['project_id']}).json()==[]

def test_document_case_origin_not_stripped(api):
    p=project(api);d=import_(api,p,[file('rule.txt',b'Minimum 5 units.')])['documents'][0]
    s=detail(api,p,d)['segments'][0]
    case=drafts(api,p,[{'reference':s['reference'],'selected_suggestions':[0]}])['drafts'][0]['case_drafts'][0]
    edited=api.put('/api/v2/cases/'+case['case_id'],json={'base_case_version':1,'requirement_refs':['free text'],'oracle_source':'unsupported replacement'})
    assert edited.status_code==422,edited.text

def test_ordinary_rule_never_approved_in_generic_case_lane(api):
    p=project(api);contract={'schema':'shipready.oracle-contract/v1','source_kind':'business_invariant','comparator_id':'shipready.ordinary_create','comparator_version':1,'required_evidence':['client_trigger','independent_readback','detail_readback'],'allowed_delay_ms':500,'ordinary_create':{'intent':'create_one','role_ref':'QA01','expected_delta':1,'require_creator_device_case_match':True,'require_detail_refresh_match':True}}
    rule=api.post(base(p)+'/requirements',json={'revision':p['revision'],'title':'Ordinary creation (no key)','source':{'document':'Independent synthetic spec','paragraph':'1','text':'One approved create produces one record.'},'expected':'One new row and correct detail','scope':'Synthetic QA role','oracle_contract':contract})
    assert rule.status_code==201,rule.text
    r=rule.json()
    assert api.post(base(p)+'/requirements/'+r['requirement_id']+'/approve',json={'requirement_version':1,'approver_ref':'QA01'}).status_code==200
    c=api.post('/api/v2/cases',json={'project_id':p['project_id'],'title':'Generic assertion is not independent database readback','requirement_refs':[r['reference']],'steps':[{'action':'open'}],'assertions':[{'kind':'text','target':{'test_id':'out'},'expected':'pass'}],'oracle_source':{'reference':r['reference']}})
    assert c.status_code==201,c.text
    approved=api.post('/api/v2/cases/'+c.json()['case_id']+'/approve',json={'case_version':1})
    assert approved.status_code==409 and approved.json()['code']=='ORACLE_EVIDENCE_LANE_UNAVAILABLE',approved.text

def test_locator_manifest_tamper_rejected(api,tmp_path):
    import sqlite3
    p=project(api)
    d=import_(api,p,[file('origin.txt',b'First\n\nSecond')])['documents'][0]
    seg=detail(api,p,d)['segments'][1]
    with sqlite3.connect(tmp_path/'upgrade.sqlite3') as conn:
        conn.execute("UPDATE v2_knowledge_segments SET locator=? WHERE project_id=? AND document_id=? AND segment_id=?",('{"kind":"lines","start_line":1,"end_line":1}',p['project_id'],d['document_id'],seg['reference']['segment_id']))
    assert api.get(base(p)+'/documents/'+d['document_id']).status_code==409
    assert drafts(api,p,[{'reference':seg['reference']}],409)['code']=='DOCUMENT_REFERENCE_INVALID'

def test_numeric_range_suggestions_and_conflicts():
    from shipready.knowledge_documents import suggestions
    prompts=suggestions('Allowed quantity between 4 and 9, except on holidays.')
    assert {'3','4','5','8','9','10'}<={s['input'] for s in prompts}
    assert all(s['expected'] is None for s in prompts)
    assert not any(s['kind'].startswith('BOUNDARY') for s in suggestions('Maximum 2.5 kilograms'))

def test_compound_permission_conflicts_actor_action_object_and_scope(api):
    """Independent finite modal controls; matching predicates only prompt review."""
    p=project(api)
    policies={
        'constraint.txt':b'Librarian role can inspect entries but shall never erase an entry.',
        'qualified.txt':b'The librarian role may erase entries during maintenance.',
        'different-role.txt':b'Curator role may erase entries during maintenance.',
        'different-action.txt':b'Librarian role can inspect entries.',
        'different-object.txt':b'Librarian role can erase archived entries.',
        'changed-actor.txt':b'Librarian role can inspect entries, but curator role may erase entries.',
        'same-actor-implicit.txt':b'Librarian role may inspect entries and may erase entries when authorized.',
    }
    documents=import_(api,p,[file(name,raw) for name,raw in policies.items()])['documents']
    by_name={d['filename']:d for d in documents}
    seg=detail(api,p,by_name['constraint.txt'])['segments'][0]
    draft=drafts(api,p,[{'reference':seg['reference'],'scope':'Synthetic maintenance review','expected':'Independent manual review'}])['drafts'][0]
    ids={h['reference']['document_id'] for h in draft['conflict_hints']}
    assert ids=={by_name['qualified.txt']['document_id'],by_name['same-actor-implicit.txt']['document_id']}
    assert all(h['candidate_kind']=='PERMISSION_POLARITY' and h['scope_status']=='UNKNOWN_SCOPE' for h in draft['conflict_hints'])
    assert draft['requirement']['review_state']=='draft'
    assert draft['case_drafts']==[]
    for name in ('qualified.txt','same-actor-implicit.txt'):
        other=detail(api,p,by_name[name])['segments'][0]
        reverse=drafts(api,p,[{'reference':other['reference']}])['drafts'][0]['conflict_hints']
        assert {h['reference']['document_id'] for h in reverse}=={by_name['constraint.txt']['document_id']}
    for name in ('different-role.txt','different-action.txt','different-object.txt','changed-actor.txt'):
        other=detail(api,p,by_name[name])['segments'][0]
        assert not drafts(api,p,[{'reference':other['reference']}])['drafts'][0]['conflict_hints']

def test_compound_conflict_appears_after_approval_blocks_new_execution(api):
    p=project(api)
    original=import_(api,p,[file('operators.txt',b'Operator role may review requests but must not archive requests.')])['documents'][0]
    s=detail(api,p,original)['segments'][0]
    r=drafts(api,p,[{'reference':s['reference'],'expected':'pass','scope':'Synthetic QA operator journey'}])['drafts'][0]['requirement']
    rid=r['requirement_id']
    approved=api.post(base(p)+'/requirements/'+rid+'/approve',json={'requirement_version':1})
    assert approved.status_code==200,approved.text
    c=api.post('/api/v2/cases',json={'project_id':p['project_id'],'title':'Isolated functional observation',
        'requirement_refs':[r['reference']],'steps':[{'action':'open'}],
        'assertions':[{'kind':'text','target':{'test_id':'out'},'expected':'pass'}],
        'oracle_source':{'reference':r['reference'],'description':'Independent reviewed case expectation'}})
    assert c.status_code==201,c.text
    cid=c.json()['case_id']
    before=api.post('/api/v2/cases/'+cid+'/approve',json={'case_version':1})
    assert before.status_code==200,before.text
    import_(api,p,[file('exception.txt',b'Operator role may archive requests if supervised.')])
    now=api.get(base(p)+'/requirements/'+rid,params={'requirement_version':1})
    assert now.json()['document_status']=='CONFLICT'
    assert api.post(base(p)+'/requirements/'+rid+'/approve',json={'requirement_version':1}).status_code==409
    blocked=api.post('/api/v2/runs',json={'project_id':p['project_id'],'revision':p['revision'],'case_ids':[cid]})
    assert blocked.status_code==409 and blocked.json()['code']=='DOCUMENT_CONFLICT_UNRESOLVED',blocked.text
    assert api.get('/api/v2/cases/'+cid).json()==before.json()
    assert api.get('/api/v2/runs',params={'project_id':p['project_id']}).json()==[]

def test_compound_permission_grammar_safe_boundaries():
    from shipready.knowledge_documents import _permission_clauses,_matching_permission
    def match(a,b):
        return _matching_permission(_permission_clauses(a),_permission_clauses(b))
    deny='Coordinator role shall never approve expense reports.'
    assert match(deny,'Coordinator role may inspect requests; may approve an expense report in training.')
    assert not match(deny,'Coordinator role may inspect requests. May approve expense reports.')
    assert not match(deny,'Coordinator role may inspect requests but if supervisor role may approve expense reports.')
    assert not match(deny,'Supervisor role may approve expense reports.')
    assert match('Receiving role is prohibited from modifying labels.',
                 'For authorized maintenance, receiving role is permitted to modify a label.')
    self_conflict='Visitor role may issue invoices but must never issue an invoice.'
    assert match(self_conflict,self_conflict)
    clauses=_permission_clauses('Visitor role may not only issue invoices but also review requests.')
    assert not any(c['negative'] for c in clauses)

def test_numbered_title_markdown_table_permission_hints(api):
    p=project(api)
    policies={
        'numbered.txt':b'AC-208 Archivist role may inspect files but must never purge a file.',
        'title.txt':b'Access appendix: Archivist role may purge files for migration.',
        'list.md':b'- [BX-14] **Archivist role** may purge files when supervised.',
        'section.md':b'### 4.2 Temporary policy: Archivist role may purge files during maintenance.',
        'table.md':b'| CL-42 | Archivist role | may purge files during authorized cleanup. |',
        'different-role.txt':b'AC-209 Registrar role may purge files.',
        'different-role-title.txt':b'Policy: Junior Archivist role may purge files for migration.',
        'different-object.txt':b'Access appendix: Archivist role may purge archived files.'}
    imported=import_(api,p,[file(name,text) for name,text in policies.items()])['documents']
    docs={d['filename']:d for d in imported}
    s=detail(api,p,docs['numbered.txt'])['segments'][0]
    result=drafts(api,p,[{'reference':s['reference'],'expected':'Independent reviewed result','scope':'Authorized synthetic workflow'}])['drafts'][0]
    assert {h['reference']['document_id'] for h in result['conflict_hints']}=={
        docs[n]['document_id'] for n in ('title.txt','list.md','section.md','table.md')}
    assert all(h['scope_status']=='UNKNOWN_SCOPE' for h in result['conflict_hints'])
    rid=result['requirement']['requirement_id']
    assert api.post(base(p)+'/requirements/'+rid+'/approve',json={'requirement_version':1}).status_code==409
    assert result['requirement']['review_state']=='draft'
    for name in ('different-role.txt','different-role-title.txt','different-object.txt'):
        x=detail(api,p,docs[name])['segments'][0]
        assert not drafts(api,p,[{'reference':x['reference']}])['drafts'][0]['conflict_hints']

def test_numbered_rule_new_heading_conflict_blocks_approved_case_queue(api):
    p=project(api)
    first=import_(api,p,[file('first.txt',b'OP-104 Dispatcher role may view orders but shall never cancel an order.')])['documents'][0]
    s=detail(api,p,first)['segments'][0]
    r=drafts(api,p,[{'reference':s['reference'],'expected':'pass','scope':'Synthetic QA'}])['drafts'][0]['requirement']
    rid=r['requirement_id']
    assert api.post(base(p)+'/requirements/'+rid+'/approve',json={'requirement_version':1}).status_code==200
    c=api.post('/api/v2/cases',json={'project_id':p['project_id'],'title':'Approved isolated functional case',
        'requirement_refs':[r['reference']],'steps':[{'action':'open'}],
        'assertions':[{'kind':'text','target':{'test_id':'out'},'expected':'pass'}],
        'oracle_source':{'reference':r['reference'],'description':'Independent reviewed expectation'}})
    assert c.status_code==201,c.text
    cid=c.json()['case_id']
    before=api.post('/api/v2/cases/'+cid+'/approve',json={'case_version':1})
    assert before.status_code==200,before.text
    import_(api,p,[file('addition.md',b'## Emergency note: Dispatcher role may cancel orders when supervised.')])
    assert api.get(base(p)+'/requirements/'+rid,params={'requirement_version':1}).json()['document_status']=='CONFLICT'
    assert api.post(base(p)+'/requirements/'+rid+'/approve',json={'requirement_version':1}).status_code==409
    r=api.post('/api/v2/runs',json={'project_id':p['project_id'],'revision':p['revision'],'case_ids':[cid]})
    assert r.status_code==409 and r.json()['code']=='DOCUMENT_CONFLICT_UNRESOLVED',r.text
    assert api.get('/api/v2/cases/'+cid).json()==before.json()
    assert api.get('/api/v2/runs',params={'project_id':p['project_id']}).json()==[]

def test_missing_table_actor_is_manual_identity_review_not_role_equivalence(api):
    p=project(api)
    docs=import_(api,p,[
        file('deny.txt',b'Fleet supervisor role must never withdraw a shipment.'),
        file('unknown.md',b'| 8 | may withdraw shipments for training. |'),
        file('different.txt',b'Fleet trainee role may withdraw shipments for training.'),
    ])['documents']
    s=detail(api,p,docs[0])['segments'][0]
    res=drafts(api,p,[{'reference':s['reference'],'expected':'Reviewed isolated result','scope':'Synthetic QA'}])['drafts'][0]
    assert len(res['conflict_hints'])==1
    hint=res['conflict_hints'][0]
    assert hint['reference']['document_id']==docs[1]['document_id']
    assert hint['candidate_kind']=='ROLE_IDENTITY_REVIEW' and hint['candidate_actor_status']=='UNKNOWN_ROLE'
    assert hint['scope_status']=='UNKNOWN_SCOPE'
    assert api.post(base(p)+'/requirements/'+res['requirement']['requirement_id']+'/approve',json={'requirement_version':1}).status_code==409

def test_structural_prefixes_do_not_merge_distinct_actual_roles():
    from shipready.knowledge_documents import _permission_clauses,_matching_permission,_unknown_role_permission
    for a,b in [
       ('Tier-2 handler role may close tickets.','Tier-3 handler role must never close a ticket.'),
       ('QA-1 role may close tickets.','QA-2 role must never close a ticket.'),
       ('R-13 Senior handler role may close tickets.','Policy note: Junior handler role must never close a ticket.'),
       ('§ 6 Customer support role may close tickets.','## Operations: Customer success role must never close a ticket.'),
    ]:
        left,right=_permission_clauses(a),_permission_clauses(b)
        assert left and right and left[0]['actor'] is not None and right[0]['actor'] is not None
        assert not _matching_permission(left,right), (a,b,left,right)
        assert not _unknown_role_permission(left,right)
    missing=_permission_clauses('Unspecified policy: may close a ticket.')
    assert missing and missing[0]['actor'] is None
    left=_permission_clauses('Clause 7.1 Handler role must never close tickets.')
    right=_permission_clauses('**R-31:** Handler role may close tickets for maintenance.')
    assert _matching_permission(left,right),(left,right)

def test_bare_alphanumeric_document_label_requires_identity_review(api):
    p=project(api)
    policies={
        'coded.txt':b'X7F91K2 Conservator role may inspect objects but shall never release an object.',
        'title.txt':b'Operational note: Conservator role may release objects during supervised transfer.',
        'marked.md':b'- [Q9M7] Conservator role may release objects for training.',
        'table.md':b'| N82J | Conservator role | may release an object when approved. |',
        'different-role.txt':b'Policy note: Junior Conservator role may release objects.',
        'different-role-code.txt':b'X8F19K7 Conservator role may release objects.',
        'different-object.txt':b'Policy note: Conservator role may release archived objects.',
        'different-code-only.txt':b'K9M2 role may release objects.',
    }
    docs={d['filename']:d for d in import_(api,p,[file(n,b) for n,b in policies.items()])['documents']}
    s=detail(api,p,docs['coded.txt'])['segments'][0]
    result=drafts(api,p,[{'reference':s['reference'],'expected':'Manual independent result','scope':'Synthetic authorized transfer'}])['drafts'][0]
    assert {h['reference']['document_id'] for h in result['conflict_hints']}=={docs[n]['document_id'] for n in ('title.txt','marked.md','table.md')}
    assert all(h['candidate_kind']=='ROLE_IDENTITY_REVIEW' and h['scope_status']=='UNKNOWN_SCOPE' for h in result['conflict_hints'])
    assert api.post(base(p)+'/requirements/'+result['requirement']['requirement_id']+'/approve',json={'requirement_version':1}).status_code==409

def test_bare_code_conflict_after_approval_blocks_new_queue(api):
    p=project(api)
    first=import_(api,p,[file('first.txt',b'Z9Q67K Coordinator role may view tasks but must never revoke a task.')])['documents'][0]
    s=detail(api,p,first)['segments'][0]
    rule=drafts(api,p,[{'reference':s['reference'],'expected':'pass','scope':'Synthetic QA'}])['drafts'][0]['requirement']
    rid=rule['requirement_id']
    assert api.post(base(p)+'/requirements/'+rid+'/approve',json={'requirement_version':1}).status_code==200
    c=api.post('/api/v2/cases',json={'project_id':p['project_id'],'title':'Synthetic independent expectation',
        'requirement_refs':[rule['reference']],'steps':[{'action':'open'}],
        'assertions':[{'kind':'text','target':{'test_id':'out'},'expected':'pass'}],
        'oracle_source':{'reference':rule['reference'],'description':'Operator reviewed independent criterion'}})
    assert c.status_code==201,c.text
    cid=c.json()['case_id']
    before=api.post('/api/v2/cases/'+cid+'/approve',json={'case_version':1})
    assert before.status_code==200,before.text
    import_(api,p,[file('addition.md',b'Notes: Coordinator role may revoke tasks when supervised.')])
    assert api.get(base(p)+'/requirements/'+rid,params={'requirement_version':1}).json()['document_status']=='CONFLICT'
    assert api.post(base(p)+'/requirements/'+rid+'/approve',json={'requirement_version':1}).status_code==409
    blocked=api.post('/api/v2/runs',json={'project_id':p['project_id'],'revision':p['revision'],'case_ids':[cid]})
    assert blocked.status_code==409 and blocked.json()['code']=='DOCUMENT_CONFLICT_UNRESOLVED',blocked.text
    assert api.get('/api/v2/cases/'+cid).json()==before.json()
    assert api.get('/api/v2/runs',params={'project_id':p['project_id']}).json()==[]

def test_bare_code_core_review_not_role_merge_across_lengths_and_hierarchy():
    from shipready.knowledge_documents import _permission_clauses,_matching_permission,_ambiguous_actor_permission,_unknown_role_permission
    plain=_permission_clauses('Policy heading: Senior operator role may transfer packages for training.')
    assert plain[0]['actor']==('senior','operator') and plain[0]['actor_core_candidate'] is None
    for code in ('A7','19Z','B2026','X9G4F2','AB0123456789ZY','Z'+'7'*63):
        coded=_permission_clauses(f'{code} Senior operator role shall never transfer a package.')
        assert coded[0]['actor']==(code.casefold(),'senior','operator')
        assert coded[0]['actor_core_candidate']==('senior','operator')
        assert not _matching_permission(coded,plain)
        assert _ambiguous_actor_permission(coded,plain) and _ambiguous_actor_permission(plain,coded)
        junior=_permission_clauses('Junior operator role may transfer packages.')
        assert not _ambiguous_actor_permission(coded,junior)
        other=_permission_clauses('M8V2 Senior operator role may transfer packages.')
        assert not _matching_permission(coded,other) and not _ambiguous_actor_permission(coded,other)
    for actor in ('R2D2','G9','[A8X2]','L2 Senior operator','LEVEL3 Senior operator','TIER2 Senior operator',
                  'Grade 4 Senior operator','A1 B2 Senior operator','Ab2 Senior operator','ABC Senior operator'):
        claim=_permission_clauses(f'{actor} role shall never transfer a package.')
        assert claim and claim[0]['actor'] is not None and claim[0]['actor_core_candidate'] is None, (actor,claim)
        assert not _ambiguous_actor_permission(claim,plain) and not _unknown_role_permission(claim,plain), (actor,claim)
    # Bracketed, heading and table cells are structurally delimited labels,
    # while a bare possible code inside a table cell is still not stripped.
    for policy in ('- [D8W9] Senior operator role may transfer packages.',
                   'M12N: Senior operator role may transfer packages.',
                   '| 7G1 | Senior operator role | may transfer packages. |'):
        row=_permission_clauses(policy)
        assert row[0]['actor']==('senior','operator') and row[0]['actor_core_candidate'] is None
    in_cell=_permission_clauses('| XG9Q Senior operator role must never transfer a package. |')
    assert in_cell[0]['actor']==('xg9q','senior','operator') and _ambiguous_actor_permission(in_cell,plain)
