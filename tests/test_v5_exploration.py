from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi import FastAPI
from fastapi.testclient import TestClient
from shipready.v2_projects import router as projects
from shipready.v2_explore import router as explorer

class ExplorationTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.env=patch.dict(os.environ,{"SHIPREADY_DATA_DIR":self.temp.name,
          "SHIPREADY_LIVE_ENABLED":"0","SHIPREADY_SOL_ENABLED":"0","SHIPREADY_SOL_AGENT_ENABLED":"0"})
        self.env.start();self.addCleanup(self.env.stop)
        self.app=FastAPI()
        self.app.include_router(projects);self.app.include_router(explorer)
        self.client=TestClient(self.app,base_url="http://127.0.0.1")
        self.addCleanup(self.client.close)

    def import_project(self,html,mode="static"):
        body={"name":"V5 exploration fixture","mode":mode,"entry":"index.html",
          "files":[{"path":"index.html","content":html},{"path":"other.html","content":"<h1>Other</h1>"}]}
        if mode=="combined":body["service"]={"base_url":"http://127.0.0.1:49123",
            "path_prefix":"/","allowed_methods":["GET"],"authorized":True}
        response=self.client.post("/projects/import",json=body)
        self.assertEqual(response.status_code,201,response.text)
        p=response.json()
        return f'/projects/{p["project_id"]}/revisions/{p["revision"]}/exploration'

    def test_discovery_without_documents_and_scope_limits(self):
        path=self.import_project('<form action="/store" method="post"><input required></form>')
        meta=self.client.get(path).json()
        self.assertEqual(meta["status"],"READY")
        self.assertEqual(meta["runtime_pages"],[])
        self.assertEqual(meta["scope"]["model_calls"],0)
        self.assertFalse(meta["scope"]["writes"])
        self.assertTrue(meta["forms"])
        for payload in ({"paths":["/other.html"],"confirm_readonly":False},
            {"paths":["/never.html"],"confirm_readonly":True},
            {"paths":["/other.html","/other.html"],"confirm_readonly":True},
            {"paths":["https://example.invalid"],"confirm_readonly":True},
            {"paths":["/other.html"],"confirm_readonly":True,"mode":"LIVE"}):
            self.assertEqual(self.client.post(path,json=payload).status_code,422)
        self.assertEqual(self.client.get(path+"?fake=1").status_code,422)

    def test_service_never_contacted_and_source_not_executed(self):
        for mode in ("combined","source"):
            path=self.import_project("<script>throw Error('not run')</script>",mode)
            self.assertEqual(self.client.get(path).json()["status"],"BLOCKED")
            row=self.client.post(path,json={"paths":["/index.html"],"confirm_readonly":True}).json()
            self.assertEqual(row["status"],"BLOCKED")
            self.assertFalse(row["runtime_pages"])
            self.assertFalse(row["observations"])

    def test_actual_browser_phenomenon_and_safe_dom(self):
        path=self.import_project("""<!doctype html><h1>DEMO</h1>
          <form action="/store" method="post"><input type="password" value="fixture-synthetic-secret">
          <input type="text" required><button>Submit</button></form>
          <a href="other.html">other</a><a href="https://example.invalid/private">offsite</a>
          <a href="/other.html?secret=fixture-synthetic">query</a>
          <script>
          const img=document.createElement('img');img.src='/missing.png';document.body.append(img);
          fetch('https://example.invalid/forbidden').catch(()=>{});
          fetch('/private-write',{method:'POST'}).catch(()=>{});
          throw Error('private error message fixture-synthetic-secret');
          </script>""")
        row=self.client.post(path,json={"paths":["/index.html"],"confirm_readonly":True}).json()
        self.assertEqual(row["status"],"OBSERVED",row)
        self.assertEqual(row["scope"]["model_calls"],0)
        self.assertFalse(row["scope"]["writes"])
        self.assertEqual(len(row["runtime_pages"]),1)
        page=row["runtime_pages"][0]
        self.assertEqual(page["form_count"],1)
        self.assertEqual(page["forms"][0]["method"],"POST")
        self.assertFalse(page["forms"][0]["submit_executed"])
        self.assertEqual(page["forms"][0]["fields"][0]["kind"],"password")
        self.assertIn("/other.html",page["links"])
        self.assertGreaterEqual(page["counts"]["policy_blocks"],1)
        kinds={o["kind"] for o in row["observations"]}
        self.assertIn("BROWSER_PAGE_ERROR",kinds)
        self.assertIn("SNAPSHOT_RESOURCE_MISSING",kinds)
        self.assertTrue(all(o["business_verdict"]=="UNKNOWN" for o in row["observations"]))
        self.assertNotIn("fixture-synthetic",str(row))
        self.assertNotIn("example.invalid",str(row))
        self.assertNotIn("private error message",str(row))
