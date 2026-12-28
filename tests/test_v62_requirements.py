from __future__ import annotations
import base64, io, hashlib, zipfile
import pytest
from fastapi import HTTPException
from reportlab.pdfgen import canvas
from shipready.v2_common import request_scope
from shipready.v2_projects import create_revision
from shipready import knowledge_documents as kd
from shipready.v62_requirements import verified_requirements


def project(name='Local docs'):
    return create_revision({'name':name,'mode':'static','files':[{'path':'index.html','content':'<!doctype html><p data-testid="status">sample</p>'}]})


def file(name, raw, **extra):
    return {'filename':name,'content_base64':base64.b64encode(raw).decode(),**extra}


def upload(project, files):
    return kd.import_documents(project['project_id'],{'revision':project['revision'],'files':files})['documents']


@pytest.fixture(autouse=True)
def local_scope(tmp_path):
    with request_scope(tmp_path):yield


def docx():
    b=io.BytesIO()
    with zipfile.ZipFile(b,'w') as z:
        z.writestr('[Content_Types].xml','<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        z.writestr('word/document.xml','''<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Reviewer can view status.</w:t></w:r></w:p></w:body></w:document>''')
    return b.getvalue()


def pdf(blank=False):
    b=io.BytesIO();c=canvas.Canvas(b)
    if not blank:c.drawString(50,780,'The status displays Saved.')
    else:c.rect(50,730,50,30,fill=1)
    c.showPage();c.save();return b.getvalue()


def test_actual_formats_and_exact_reference():
    p=project(); other=project('Other')
    assert verified_requirements(p['project_id'],p['revision'])['segments']==[]
    files=[file('requirements.txt','功能说明\n\n当点击保存时显示成功。'.encode()),file('readme.md',b'# Manual\n\nMaximum 5.'),file('roles.docx',docx()),file('status.pdf',pdf())]
    docs=upload(p,files);result=verified_requirements(p['project_id'],p['revision'])
    assert result['model_calls']==0 and len(result['documents'])==4
    assert len(result['segments'])==6
    for s in result['segments']:
        r=s['reference'];assert r==s['source']['document_ref']
        assert hashlib.sha256(s['source']['text'].encode()).hexdigest()==r['text_sha256']
        exact=verified_requirements(p['project_id'],p['revision'],r['document_id'],r['version'])
        assert s in exact['segments']
    assert verified_requirements(other['project_id'],other['revision'])['segments']==[]
    with pytest.raises(HTTPException) as e:verified_requirements(other['project_id'],other['revision'],docs[0]['document_id'],1)
    assert e.value.status_code==404


def test_version_and_scope_fail_closed():
    p=project();a=upload(p,[file('first.txt',b'Original')])[0]
    new=upload(p,[file('new.txt',b'Revised',document_id=a['document_id'],base_version=1)])[0]
    assert new['version']==2
    with pytest.raises(HTTPException) as e:verified_requirements(p['project_id'],p['revision'],a['document_id'],1)
    assert e.value.status_code==409
    out=verified_requirements(p['project_id'],p['revision'])
    assert [d['version'] for d in out['documents']]==[2]
    assert [s['source']['text'] for s in out['segments']]==['Revised']
    for params in ((a['document_id'],None),(None,1),('bad',1),(a['document_id'],True)):
        with pytest.raises(HTTPException) as e:verified_requirements(p['project_id'],p['revision'],*params)
        assert e.value.status_code==422


@pytest.mark.parametrize('mutate',["UPDATE v2_knowledge_segments SET text='tampered'",'DELETE FROM v2_knowledge_segments','UPDATE v2_knowledge_documents SET original=x\'00\''])
def test_tamper_and_missing_segments_rejected(mutate):
    p=project();upload(p,[file('scope.txt',b'First\n\nSecond')]);
    with kd.db() as conn,conn:conn.execute(mutate)
    with pytest.raises(HTTPException) as e:verified_requirements(p['project_id'],p['revision'])
    assert e.value.status_code==409


def test_ocr_unknown_and_bad_documents_not_fake_rules():
    p=project();doc=upload(p,[file('scan.pdf',pdf(blank=True))])[0]
    result=verified_requirements(p['project_id'],p['revision'],doc['document_id'],1)
    assert result['segments']==[] and doc['status']=='OCR_REQUIRED'
    for bad in (file('../escape.txt',b'unsafe'),file('invalid.pdf',b'bad PDF'),file('invalid.txt',b'\xff'),file('execute.exe',b'bad')):
        with pytest.raises(HTTPException):upload(p,[bad])
    assert len(verified_requirements(p['project_id'],p['revision'])['documents'])==1