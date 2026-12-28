"""Exercise the mounted V6 routes through the real local authentication gate."""
from pathlib import Path
from fastapi.testclient import TestClient
from shipready.api import create_app
from shipready import v2_projects

ORIGIN = "http://127.0.0.1:8765"


def test_preflight_stream_limit_auth_and_scope(tmp_path, monkeypatch):
    def auth_header(client):
        return {"Origin": ORIGIN, "X-ShipReady-CSRF": client.get("/api/v6/auth/session").json()["csrf_token"]}
    with TestClient(create_app(data_dir=tmp_path / "personal", auth_mode="personal"), base_url=ORIGIN) as c:
        payload = {"name":"Synthetic independent import", "mode":"source",
                   "files":[{"path":"main.py","content":"def check():\n    return 1\n"}]}
        route = "/api/v6/projects/import-preflight"
        assert c.post(route,json=payload).status_code in (401,403)
        assert c.post("/api/v6/auth/setup",json={"username":"owner.synthetic","password":"synthetic-test-only-secret"},headers=auth_header(c)).status_code == 200
        assert c.post(route,json=payload).status_code == 403
        # 2 MiB ordinary JSON guard is bypassed only for the preflight's
        # bounded v2 reader. The reader still applies its own exact limit.
        big = {**payload,"files":[{"path":"a.txt","content":"x"*(2*1024*1024+1)}]}
        old_limit = v2_projects.MAX_FILE_BYTES
        monkeypatch.setattr(v2_projects,"MAX_FILE_BYTES",3*1024*1024)
        response = c.post(route,json=big,headers=auth_header(c))
        assert response.status_code == 200,response.text
        assert response.json()["source_persisted"] is False
        assert c.get("/api/v2/projects").json() == []
        monkeypatch.setattr(v2_projects,"MAX_FILE_BYTES",old_limit)
        first=c.post(route,json=payload,headers=auth_header(c)).json()
        assert first["status"]=="READY_TO_IMPORT" and first["target_commands_executed"] is False
        saved=c.post("/api/v2/projects/import",json=payload,headers=auth_header(c)).json()
        assert c.post(route,json=payload,headers=auth_header(c)).json()["status"]=="DUPLICATE_SNAPSHOT"
        scope=f"/api/v6/projects/{saved['project_id']}/revisions/{saved['revision']}"
        tree=c.get(scope+"/feature-tree").json()
        f=next(x for mod in tree["nodes"] for x in mod.get("children",[]) if x.get("source_ref_ids"))
        label_path=scope+"/feature-labels/"+f["id"]
        data={"manual_label":"Reviewed synthetic function","manual_parent":None,"expected_version":0}
        assert c.put(label_path,json=data).status_code == 403
        updated=c.put(label_path,json=data,headers=auth_header(c))
        assert updated.status_code == 200,updated.text
        assert updated.json()["alters_source"] is False
        assert c.put(label_path,json=data,headers=auth_header(c)).status_code == 409
    with TestClient(create_app(data_dir=tmp_path/"demo",auth_mode="demo"),base_url=ORIGIN) as d:
        assert d.post("/api/v6/auth/login",json={"username":"demo.viewer","password":"demo-only"},headers=auth_header(d)).status_code == 200
        assert d.post(route,json=payload,headers=auth_header(d)).status_code == 403
        assert d.put(label_path,json=data,headers=auth_header(d)).status_code == 403
