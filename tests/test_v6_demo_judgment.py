from __future__ import annotations
import hashlib,tempfile,unittest
from pathlib import Path
from fastapi.testclient import TestClient
from shipready.api import create_app

class DemoJudgment(unittest.TestCase):
 def test_real_seed_and_judgment_history_reset(self):
  with tempfile.TemporaryDirectory() as tmp:
   root=Path(tmp)/'demo';base='http://localhost:7861'
   with TestClient(create_app(data_dir=root,auth_mode='demo'),base_url=base) as c:
    def header():return {'Origin':base,'X-ShipReady-CSRF':c.get('/api/v6/auth/session').json()['csrf_token']}
    self.assertEqual(c.get('/api/v6/demo/guide').status_code,401)
    self.assertEqual(c.post('/api/v6/auth/login',json={'username':'demo.viewer','password':'demo-only'},headers=header()).status_code,200)
    guide=c.get('/api/v6/demo/guide');self.assertEqual(guide.status_code,200,guide.text);g=guide.json()
    self.assertEqual((g['before_actual'],g['after_actual'],g['expected']),(2125,5500,5500));self.assertEqual(g['model_calls'],0);self.assertFalse(g['auto_apply'])
    self.assertFalse(g['observed_comparison']['business_certification'])
    scope=f'/api/v6/projects/{g["project_id"]}/revisions/{g["baseline_revision"]}/judgments/{g["problem_id"]}'
    rid=g['baseline_run_id'];q={'run_id':rid};old=c.get(scope,params=q).json();self.assertEqual(old['version'],0)
    files=list((root/'v2-evidence').rglob('*'));before={str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in files if p.is_file()}
    body={'run_id':rid,'decision':'NEEDS_EVIDENCE','note':'Synthetic human note','base_version':0}
    r=c.put(scope,params=q,json=body,headers=header());self.assertEqual(r.status_code,200,r.text);self.assertEqual(r.json()['version'],1)
    self.assertEqual(c.put(scope,json=body,headers=header()).status_code,409)
    self.assertEqual(c.put(scope,json=body|{'base_version':1,'decision':'CONFIRMED','note':'New human note'},headers=header()).status_code,200)
    hist=c.get(scope+'/history',params=q).json()['rows'];self.assertEqual([v['version'] for v in hist],[2,1]);self.assertEqual(hist[1]['note'],'Synthetic human note')
    self.assertEqual(c.get(scope,params={'run_id':g['current_run_id']}).status_code,404)
    self.assertEqual(c.get('/api/v6/demo/guide').json()['before_actual'],2125)
    self.assertEqual(c.post('/api/v6/demo/reset',json={},headers=header()).status_code,200)
    self.assertEqual(c.get(scope,params=q).json()['version'],0)
    self.assertEqual(before,{str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in files if p.is_file()})
   with TestClient(create_app(data_dir=root,auth_mode='demo'),base_url=base) as c:
    hdr={'Origin':base,'X-ShipReady-CSRF':c.get('/api/v6/auth/session').json()['csrf_token']}
    self.assertEqual(c.post('/api/v6/auth/login',json={'username':'demo.viewer','password':'demo-only'},headers=hdr).status_code,200)
    self.assertEqual(c.get('/api/v6/demo/guide').status_code,200)
