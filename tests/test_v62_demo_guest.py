"""Guest entry is isolated, origin-bound, and does not accept personal claims."""
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from shipready.v6_auth import AuthRuntime

DEMO_ORIGIN='http://localhost:7861'
OWNER_ORIGIN='http://127.0.0.1:7860'

class DemoGuestTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)

    def client(self,mode='demo',origin=DEMO_ORIGIN):
        app=FastAPI()
        auth=AuthRuntime(self.root/mode,mode)
        @app.middleware('http')
        async def gate(request:Request,call_next):
            result=await auth.gate(request)
            return result if result is not None else await call_next(request)
        @app.api_route('/api/{path:path}',methods=['GET','POST','PUT','PATCH','DELETE'])
        async def protected(path:str):
            return {'ok':True}
        return TestClient(app,base_url=origin)

    def session(self,c):
        response=c.get('/api/v6/auth/session')
        self.assertEqual(response.status_code,200)
        return response.json()

    def call(self,c,path,body=None,headers=None,method='POST'):
        if headers is None:
            state=self.session(c)
            headers={'Origin':str(c.base_url).rstrip('/'),'X-ShipReady-CSRF':state['csrf_token']}
        return c.request(method,path,json={} if body is None else body,headers=headers)

    def test_guest_requires_post_handshake_with_exact_csrf_and_origin(self):
        with self.client() as c:
            state=self.session(c)
            self.assertFalse(state['authenticated'])
            self.assertEqual(c.get('/api/v2/projects').status_code,401)
            self.assertEqual(c.get('/api/v6/auth/demo-enter').status_code,405)
            self.assertEqual(c.post('/api/v6/auth/demo-enter',json={}).status_code,403)
            bad={'Origin':'http://127.0.0.1:7861','X-ShipReady-CSRF':state['csrf_token']}
            self.assertEqual(self.call(c,'/api/v6/auth/demo-enter',headers=bad).status_code,403)
            bad={'Origin':DEMO_ORIGIN,'X-ShipReady-CSRF':'0'*64}
            self.assertEqual(self.call(c,'/api/v6/auth/demo-enter',headers=bad).status_code,403)
            self.assertEqual(self.call(c,'/api/v6/auth/demo-enter',{'password':'never-needed'}).status_code,422)
            r=self.call(c,'/api/v6/auth/demo-enter')
            self.assertEqual(r.status_code,200)
            self.assertEqual(r.json()['username'],'demo.viewer')
            self.assertTrue(r.json()['authenticated'])
            self.assertIn('HttpOnly',r.headers['set-cookie'])
            self.assertIn('SameSite=strict',r.headers['set-cookie'])
            self.assertEqual(c.get('/api/v2/projects').status_code,200)
            self.assertEqual(self.call(c,'/api/v6/auth/demo-enter').status_code,200)

    def test_recover_from_concurrent_first_session_cookie_race(self):
        with self.client() as c:
            first=self.session(c)
            # Two fresh-tab GETs can arrive before either cookie is set. The
            # later response overwrites the shared pre-cookie; an older CSRF
            # token must fail, not be accepted as a bypass.
            c.cookies.clear()
            second=self.session(c)
            self.assertNotEqual(first['csrf_token'],second['csrf_token'])
            stale={'Origin':DEMO_ORIGIN,'X-ShipReady-CSRF':first['csrf_token']}
            self.assertEqual(self.call(c,'/api/v6/auth/demo-enter',headers=stale).status_code,403)
            # Recover only through a fresh same-origin session/CSRF handshake.
            current=self.session(c)
            self.assertEqual(current['csrf_token'],second['csrf_token'])
            fresh={'Origin':DEMO_ORIGIN,'X-ShipReady-CSRF':current['csrf_token']}
            self.assertTrue(self.call(c,'/api/v6/auth/demo-enter',headers=fresh).json()['authenticated'])
    def test_arbitrary_dummy_fields_not_stored_or_used_as_identity(self):
        with self.client() as c:
            for values in ({}, {'username':'随便！','password':'任意输入'}, {'username':'x','password':''}, {'username':'abc def','password':'!@#$','remember':True}):
                r=self.call(c,'/api/v6/auth/login',values)
                self.assertEqual(r.status_code,200,r.text)
                self.assertEqual(r.json()['username'],'demo.viewer')
                self.assertEqual(self.call(c,'/api/v6/auth/logout').status_code,200)
            self.assertEqual(self.call(c,'/api/v6/auth/login',{'password':'x'*129}).status_code,422)
            with closing(sqlite3.connect(self.root/'demo'/'v6-auth.sqlite3')) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM account').fetchone()[0],0)
                self.assertEqual(db.execute('SELECT count(*) FROM sessions').fetchone()[0],0)

    def test_personal_bypass_rejected_and_guest_token_has_no_authority(self):
        with self.client() as d:
            self.assertEqual(self.call(d,'/api/v6/auth/demo-enter').status_code,200)
            token=d.cookies.get('shipready_v6_demo_session')
        with self.client('personal',OWNER_ORIGIN) as p:
            p.cookies.set('shipready_v6_personal_session',token)
            self.assertFalse(self.session(p)['authenticated'])
            self.assertEqual(self.call(p,'/api/v6/auth/demo-enter').status_code,403)
            self.assertEqual(p.get('/api/v2/projects').status_code,401)
            self.assertEqual(self.call(p,'/api/v6/auth/login',{'username':'random.user','password':'dummy'}).status_code,401)
            self.assertTrue(self.session(p)['setup_required'])

    def test_demo_mutations_only_precise_synthetic_flow_and_existing_allowed(self):
        with self.client() as c:
            self.assertEqual(self.call(c,'/api/v6/auth/demo-enter').status_code,200)
            for path in ('/api/v6/demo/reset','/api/v6/demo/qa-flow/run'):
                self.assertEqual(self.call(c,path).status_code,200)
                self.assertEqual(self.call(c,path,method='PUT').status_code,403)
            for path in ('/api/v6/demo/qa-flow/run/other','/api/v2/runs','/api/v2/projects','/api/v6/projects','/api/v6/demo/qa-flow/upload','/api/v6/requirements/import'):
                self.assertEqual(self.call(c,path).status_code,403,path)
            self.assertEqual(c.post('/api/v6/demo/qa-flow/run',json={}).status_code,403)
            self.assertEqual(c.get('/api/v2/model-status').status_code,403)

    def test_multiple_guest_browsers_survive_each_other(self):
        with self.client() as first:
            self.assertEqual(self.call(first,'/api/v6/auth/demo-enter').status_code,200)
            with self.client() as second:
                self.assertEqual(self.call(second,'/api/v6/auth/demo-enter').status_code,200)
                self.assertTrue(self.session(first)['authenticated'])
                self.assertTrue(self.session(second)['authenticated'])
                self.assertEqual(first.get('/api/v2/projects').status_code,200)