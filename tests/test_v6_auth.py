from __future__ import annotations
import json
import sqlite3
from contextlib import closing
import tempfile
import unittest
from pathlib import Path
from fastapi.testclient import TestClient
from shipready.api import create_app
from shipready.v6_auth import SESSION_TTL

ORIGIN='http://127.0.0.1:7860'
DEMO_ORIGIN='http://localhost:7861'
PASSWORD='synthetic-owner-only-pass-123'

class AuthTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
    def start(self,mode='personal',path=None,origin=ORIGIN):
        return TestClient(create_app(data_dir=path or self.root/'personal',auth_mode=mode),base_url=origin)
    def session(self,c):
        response=c.get('/api/v6/auth/session'); self.assertEqual(response.status_code,200,response.text);return response.json()
    def post(self,c,action,body,*,origin=None,token=None):
        state=self.session(c) if token is None else None
        return c.post('/api/v6/auth/'+action,json=body,headers={'Origin':origin or str(c.base_url).rstrip('/'),'X-ShipReady-CSRF':token if token is not None else state['csrf_token']})
    def setup(self,c,remember=True):
        return self.post(c,'setup',{'username':'owner.test','password':PASSWORD,'remember':remember})
    def test_protected_setup_session_persistence_and_revocation(self):
        with self.start() as c:
            self.assertEqual(c.get('/api/v2/projects').status_code,401)
            self.assertEqual(c.get('/api/projects').status_code,401)
            self.assertEqual(c.get('/docs').status_code,401)
            self.assertTrue(self.session(c)['setup_required'])
            self.assertEqual(c.post('/api/v6/auth/setup',json={'username':'owner.test','password':PASSWORD}).status_code,403)
            login=self.setup(c);self.assertEqual(login.status_code,200,login.text)
            self.assertTrue(login.json()['authenticated']);self.assertIn('HttpOnly',login.headers['set-cookie']);self.assertIn('SameSite=strict',login.headers['set-cookie']);self.assertIn(f'Max-Age={SESSION_TTL}',login.headers['set-cookie'])
            self.assertEqual(c.get('/api/v2/projects').status_code,200)
            cookies=c.cookies;token=c.cookies.get('shipready_v6_personal_session')
            self.assertNotIn(PASSWORD,(self.root/'personal'/'v6-auth.sqlite3').read_bytes().decode('latin-1'))
            self.assertNotIn(token,(self.root/'personal'/'v6-auth.sqlite3').read_bytes().decode('latin-1'))
        with self.start() as c:
            c.cookies.update(cookies);self.assertTrue(self.session(c)['authenticated'])
            self.assertEqual(self.post(c,'logout',{}).status_code,200)
            c.cookies.set('shipready_v6_personal_session',token);self.assertFalse(self.session(c)['authenticated']);self.assertEqual(c.get('/api/v2/projects').status_code,401)
    def test_wrong_origin_wrong_host_and_csrf(self):
        with self.start() as c:
            a=self.session(c)
            self.assertEqual(c.get('/api/v6/auth/session',headers={'Host':'evil.test'}).status_code,403)
            self.assertEqual(self.post(c,'setup',{'username':'owner.test','password':PASSWORD},origin='http://127.0.0.1:7861',token=a['csrf_token']).status_code,403)
            self.assertEqual(self.post(c,'setup',{'username':'owner.test','password':PASSWORD},token='0'*64).status_code,403)
            self.assertEqual(self.setup(c).status_code,200)
            self.assertEqual(c.post('/api/v2/cases',json={}).status_code,403)
            old=self.session(c)['csrf_token'];self.assertEqual(self.post(c,'logout',{},token=old).status_code,200)
            self.assertEqual(self.post(c,'login',{'username':'owner.test','password':PASSWORD},token=old).status_code,403)
    def test_wrong_credentials_expired_changepw_and_legacy_no_bypass(self):
        with self.start() as c:
            self.assertEqual(self.setup(c,False).status_code,200)
            token=c.cookies.get('shipready_v6_personal_session')
            with closing(sqlite3.connect(self.root/'personal'/'v6-auth.sqlite3')) as db, db: db.execute('UPDATE sessions SET expires=0')
            self.assertFalse(self.session(c)['authenticated']);self.assertEqual(c.get('/api/v2/projects').status_code,401)
            self.assertEqual(self.post(c,'login',{'username':'other.user','password':PASSWORD}).status_code,401)
            self.assertEqual(self.post(c,'login',{'username':'owner.test','password':'incorrect'}).status_code,401)
            self.assertEqual(self.post(c,'login',{'username':'owner.test','password':PASSWORD}).status_code,200)
            current=c.cookies.get('shipready_v6_personal_session')
            new='synthetic-replacement-pass-456'
            self.assertEqual(self.post(c,'change-password',{'current_password':PASSWORD,'new_password':new}).status_code,200)
            c.cookies.set('shipready_v6_personal_session',current);self.assertFalse(self.session(c)['authenticated'])
            self.assertEqual(self.post(c,'login',{'username':'owner.test','password':PASSWORD}).status_code,401)
            self.assertEqual(self.post(c,'login',{'username':'owner.test','password':new}).status_code,200)
        with self.start('legacy') as c:
            self.assertEqual(self.session(c)['mode'],'personal');self.assertEqual(c.get('/api/v2/projects').status_code,401)
    def test_demo_isolated_and_readonly_no_model(self):
        with self.start() as p:
            self.assertEqual(self.setup(p).status_code,200);personal=p.cookies.get('shipready_v6_personal_session')
            path=self.root/'personal'/'v6-auth.sqlite3'; before=path.read_bytes()
        with self.start('demo',self.root/'demo',DEMO_ORIGIN) as d:
            self.assertFalse(self.session(d)['setup_required']);d.cookies.set('shipready_v6_personal_session',personal)
            self.assertEqual(d.get('/api/v2/projects').status_code,401)
            self.assertEqual(self.post(d,'login',{'username':'demo.viewer','password':'demo-only'}).status_code,200)
            self.assertEqual(d.get('/api/v2/projects').status_code,200)
            state=self.session(d);headers={'Origin':DEMO_ORIGIN,'X-ShipReady-CSRF':state['csrf_token']}
            self.assertEqual(d.post('/api/v2/runs',json={},headers=headers).status_code,403)
            self.assertEqual(d.get('/api/v2/model-status').status_code,403)
            self.assertEqual(self.post(d,'setup',{'username':'someone.test','password':PASSWORD}).status_code,409)
        self.assertEqual(before,path.read_bytes())
        with self.assertRaises(RuntimeError):
            with self.start('demo',self.root/'personal',DEMO_ORIGIN):pass
    def test_legacy_injected_empty_store_still_regressions(self):
        with self.start('legacy') as c:
            self.assertEqual(self.session(c)['mode'],'legacy');self.assertEqual(c.get('/api/v2/projects').status_code,200)
