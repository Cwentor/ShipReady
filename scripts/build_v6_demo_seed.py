"""Build an offline demo seed from the shipped public fixture, never user data.

Run explicitly in a fresh build directory with a sandboxed Chromium. The
resulting ZIP contains only synthetic snapshots, an independent run ledger,
and actual evidence from that build. No credentials or model data.
"""
from __future__ import annotations
import hashlib,json,os,sqlite3,time,zipfile
from pathlib import Path
from fastapi.testclient import TestClient
from shipready.api import create_app
ROOT=Path(__file__).resolve().parents[1]

def build(work:Path,out:Path):
    work=work.resolve();out=out.resolve()
    if work.exists() and any(work.iterdir()):raise ValueError('A fresh demo build directory is required')
    work.mkdir(parents=True,exist_ok=True)
    if not os.environ.get('SHIPREADY_CHROMIUM_EXECUTABLE'):raise RuntimeError('Explicit sandboxed Chromium is required')
    for name in ('SHIPREADY_LIVE_ENABLED','SHIPREADY_ENABLE_SOL','SHIPREADY_SOL_ENABLED','SHIPREADY_SOL_AGENT_ENABLED'):
        os.environ[name]='0'
    os.environ['SHIPREADY_REQUIRE_BROWSER']='1'
    with TestClient(create_app(data_dir=work,auth_mode='legacy'),base_url='http://127.0.0.1') as c:
        def req(method,path,payload=None,code=200):
            r=c.request(method,'/api/v2'+path,**({'json':payload} if payload is not None else {}))
            if r.status_code!=code:raise RuntimeError(f'Demo build {method} {path}: unexpected {r.status_code}')
            return r.json()
        def files(tag):
            folder=ROOT/'examples'/'upgrade'/tag
            return [{'path':p.relative_to(folder).as_posix(),'content':p.read_text('utf-8')} for p in sorted(folder.rglob('*')) if p.is_file()]
        name='订单金额 · 离线合成演示'
        b=req('POST','/projects/import',{'name':name,'mode':'static','entry':'index.html','files':files('B')},201)
        pid=b['project_id']
        case=req('POST','/cases',{'project_id':pid,'title':'金额独立验收（演示合成订单）','requirement_refs':['R1：合成订单数量×单价'],'preconditions':[], 'steps':[{'action':'open'}],'assertions':[{'kind':'money_cents','target':{'test_id':'dashboard-total'},'expected':5500}], 'oracle_source':'独立合成预期：3×1250+2×875=5500分。'},201)
        case=req('POST',f'/cases/{case["case_id"]}/approve',{})
        v=req('POST',f'/projects/{pid}/revisions',{'name':name,'mode':'static','entry':'index.html','parent_revision':b['revision'],'files':files('C')},201)
        def run(project,wanted):
            row=req('POST','/runs',{'project_id':pid,'revision':project['revision'],'case_ids':[case['case_id']],'case_versions':{case['case_id']:case['case_version']}},202)
            for _ in range(300):
                row=req('GET',f'/runs/{row["run_id"]}')
                if row['status'] not in ('QUEUED','RUNNING'):break
                time.sleep(.1)
            assert row['status']==wanted, row['status'];return row
        after=run(v,'PASS');before=run(b,'FAIL') # baseline is most recent for default view
        rid=before['run_id'];current=after['run_id']
        cardset=req('GET',f'/runs/{rid}/problem-cards?retest_run_id={current}')
        card=next(x for x in cardset['cards'] if x['actual']==2125)
        assert card['expected']==5500 and cardset['model_calls']==0 and card['observed_comparison']['current_actual']==5500
        assert any(x['path']=='src/math.js' for x in card['source_candidates'])
        guide={'project_id':pid,'baseline_revision':b['revision'],'current_revision':v['revision'],'baseline_run_id':rid,'current_run_id':current,'problem_id':card['problem_id'],'source_path':'src/math.js','symbol':'calculateTotal','kind':'SYNTHETIC_PUBLIC_FIXTURE_REAL_RUN','label':'离线演示 · 合成项目的真实运行记录（非 AutoTest 实测）','expected':5500,'before_actual':2125,'after_actual':5500,'before':'return orders.reduce((sum, order) => sum + order.cents, 0);','after':'return orders.reduce((sum, order) => sum + order.units * order.cents, 0);','suggestion':'示例人工提供的新版本增加数量乘数。系统仅比较用户提供的两个版本，不自动写入。','limitations':['固定手工规则的真实观察对照，不是正式业务签收或新AI结果。']}
    # SQLite backup seals a consistent portable database without raw WAL files.
    sealed=out.with_suffix('.sqlite3.tmp')
    if sealed.exists():raise ValueError('Temporary output exists')
    with sqlite3.connect(work/'upgrade.sqlite3') as src, sqlite3.connect(sealed) as dst:src.backup(dst)
    items={'upgrade.sqlite3':sealed.read_bytes(),'v6-demo-guide.json':(json.dumps(guide,ensure_ascii=False,indent=2)+'\n').encode()}
    sealed.unlink()
    for root_name in ('v2_projects','v2-evidence'):
        for p in sorted((work/root_name).rglob('*')):
            if p.is_file() and not p.is_symlink():items[p.relative_to(work).as_posix()]=p.read_bytes()
    manifest={k:hashlib.sha256(v).hexdigest() for k,v in sorted(items.items())}
    out.parent.mkdir(parents=True,exist_ok=True)
    with zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED) as z:
        for name,data in sorted(items.items()):z.writestr(name,data)
        z.writestr('DEMO_MANIFEST.json',json.dumps(manifest,sort_keys=True))
    print(json.dumps({'files':len(items),'zip_sha256':hashlib.sha256(out.read_bytes()).hexdigest(),'guide':guide},ensure_ascii=False))
if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser();p.add_argument('work',type=Path);p.add_argument('output',type=Path);a=p.parse_args();build(a.work,a.output)
