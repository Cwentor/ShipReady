from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from shipready import v2_projects as projects
from shipready import v6_feature_tree as tree
from shipready import v6_feature_labels as labels


@pytest.fixture()
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("SHIPREADY_DATA_DIR", str(tmp_path / "data"))
    return tmp_path


def create(name="Independent inventory", *, change=False, project=None):
    files = {"billing.py": "def calculate_invoice():\n    return " + ("2" if change else "1") + "\n",
             "warehouse.py": "def submit_stock():\n    return 3\n"}
    payload = {"mode": "source", "files": [{"path": p, "content": s} for p, s in files.items()]}
    if project is None:
        payload["name"] = name
    else:
        payload["parent_revision"] = project["revision"]
    return projects.create_revision(payload, project["project_id"] if project else None)


def fetch(meta, scope="all"):
    return tree.get_feature_tree(meta["project_id"], meta["revision"], scope)


def find(meta):
    m = {row["path"]: row for row in fetch(meta)["nodes"]}
    return m["billing.py"], m["billing.py"]["children"][0], m["warehouse.py"], m["warehouse.py"]["children"][0]


def url(meta, feature_id):
    return f"/api/v6/projects/{meta['project_id']}/revisions/{meta['revision']}/feature-labels/{feature_id}"


def client():
    app = FastAPI()
    app.include_router(tree.router, prefix="/api/v6")
    app.include_router(labels.router, prefix="/api/v6")
    return TestClient(app)


def edit(version=0, label=None, parent=None):
    return {"expected_version": version, "manual_label": label, "manual_parent": parent}


def put(meta, fid, version=0, label=None, parent=None):
    return labels.put_feature_label(meta["project_id"], meta["revision"], fid, edit(version, label, parent))


def test_actual_routes_manual_relabel_reparent_reset_preserve_original(store):
    meta = create()
    billing, feature, warehouse, _ = find(meta)
    original_ref_ids = feature["source_ref_ids"]
    assert feature["manual_label"] is None and feature["auto_parent"] == billing["id"]
    assert feature["effective_parent"] == billing["id"] and feature["label_version"] == 0
    source = projects.read_snapshot_file(meta["project_id"], meta["revision"], "billing.py")
    c = client()
    path = url(meta, feature["id"])
    initial = c.get(path)
    assert initial.status_code == 200
    initial = initial.json()
    assert initial["version"] == 0
    assert set(x["id"] for x in initial["parent_choices"]) == {billing["id"], warehouse["id"]}
    resp = c.put(path, json=edit(0, "人工归类Zebra", warehouse["id"]))
    assert resp.status_code == 200, resp.text
    row = resp.json()
    assert row["version"] == 1 and row["manual_parent"] == warehouse["id"]
    assert row["auto_label"] == feature["label"] and row["auto_parent"] == billing["id"]
    assert row["effective_label"] == "人工归类Zebra" and row["effective_parent"] == warehouse["id"]
    assert row["alters_source"] is False and row["alters_execution_scope"] is False
    after = fetch(meta)
    binding, saved, _, _ = find(meta)
    assert binding["id"] == billing["id"] and saved["id"] == feature["id"]
    assert saved["label"] == feature["label"] and saved["auto_parent"] == billing["id"]
    assert saved["effective_label"] == "人工归类Zebra" and saved["manual_parent_available"] is True
    assert saved["source_ref_ids"] == original_ref_ids
    assert saved["effective_parent"] == warehouse["id"]
    assert tree.resolve_feature_scope(meta["project_id"], meta["revision"], "feature:"+feature["id"])["paths"] == ["billing.py"]
    assert tree.resolve_feature_scope(meta["project_id"], meta["revision"], "feature:"+feature["id"])["source_ref_ids"] == original_ref_ids
    assert tree.resolve_feature_scope(meta["project_id"], meta["revision"], "feature:"+warehouse["id"])["paths"] == ["warehouse.py"]
    assert fetch(meta, "text:Zebra")["scope_resolution"]["paths"] == ["billing.py"]
    assert projects.read_snapshot_file(meta["project_id"], meta["revision"], "billing.py") == source
    assert c.get(path).json()["version"] == 1
    # A fresh app instance uses the same local record, not UI transient state.
    c2 = client()
    assert c2.get(path).json()["effective_label"] == "人工归类Zebra"
    reset = c2.put(path, json=edit(1, None, None)).json()
    assert reset["version"] == 2 and reset["effective_label"] == initial["auto_label"]
    assert reset["effective_parent"] == billing["id"]
    history = c2.get(path+"/history").json()
    assert [r["version"] for r in history["rows"]] == [2,1] and history["total_count"] == 2
    assert history["rows"][0]["manual_label"] is None
    assert history["rows"][1]["manual_label"] == "人工归类Zebra"
    assert fetch(meta)["content_digest"] == after["content_digest"] == meta["content_digest"]


def test_module_edit_only_name_parent_options_and_noop(store):
    meta = create()
    billing, leaf, warehouse, _ = find(meta)
    untouched = put(meta, billing["id"])
    assert untouched["version"] == 0 and untouched["parent_choices"] == []
    module = put(meta, warehouse["id"], label="仓储调度模块")
    assert module["kind"] == "module" and module["version"] == 1 and module["manual_parent"] is None
    assert put(meta, warehouse["id"], 1, "仓储调度模块")["version"] == 1
    choices = labels.get_feature_label(meta["project_id"], meta["revision"], leaf["id"])["parent_choices"]
    assert next(x for x in choices if x["id"] == warehouse["id"])["label"] == "仓储调度模块"
    assert put(meta, leaf["id"], parent=billing["id"])["version"] == 0  # already automatic parent
    with pytest.raises(HTTPException) as e:
        put(meta, warehouse["id"], 1, "x", billing["id"])
    assert e.value.status_code == 422


def test_cross_scope_cycle_leaf_parent_and_stale_version_refused(store):
    a = create()
    a_billing, a_leaf, a_warehouse, a_other = find(a)
    b = create("Another project")
    b_billing, _, _, _ = find(b)
    rev2 = create(change=True, project=a)
    new_billing, new_leaf, _, _ = find(rev2)
    for parent in (a_leaf["id"], a_other["id"], b_billing["id"], new_billing["id"]):
        with pytest.raises(HTTPException) as e:
            put(a, a_leaf["id"], label="x", parent=parent)
        assert e.value.status_code == 422
    for meta, fid in ((b, a_leaf["id"]), (rev2, a_leaf["id"]), (a, new_leaf["id"])):
        with pytest.raises(HTTPException) as e:
            put(meta, fid, label="wrong scope")
        assert e.value.status_code == 404
    assert put(a, a_leaf["id"], label="version one")["version"] == 1
    with pytest.raises(HTTPException) as e:
        put(a, a_leaf["id"], 0, "lost update", a_warehouse["id"])
    assert e.value.status_code == 409 and e.value.detail["code"] == "FEATURE_LABEL_STALE"
    assert labels.get_feature_label(a["project_id"], a["revision"], a_leaf["id"])["manual_label"] == "version one"
    assert labels.get_feature_label(rev2["project_id"], rev2["revision"], new_leaf["id"])["version"] == 0


def test_concurrent_edit_same_base_version_only_one_commits(store):
    meta = create()
    _, leaf, warehouse, _ = find(meta)
    def attempt(name):
        try:
            return put(meta, leaf["id"], 0, name, warehouse["id"])
        except HTTPException as e:
            return e.status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, ["alpha", "beta"]))
    assert sum(isinstance(x, dict) for x in results) == 1
    assert 409 in results
    assert labels.get_feature_label(meta["project_id"], meta["revision"], leaf["id"])["version"] == 1


def test_invalid_edit_json_and_sensitive_invalid_input_not_echoed(store):
    meta = create()
    _, node, _, _ = find(meta)
    c = client()
    path = url(meta, node["id"])
    for payload in (edit(True, "wrong"), edit(-1, "wrong"), edit(0," "), edit(0,"line\nname"),
                    edit(0,"x"*121), edit(0,"label","../outside"),
                    {**edit(0, "name"), "password": "raw-secret-test-marker"}):
        response = c.put(path, json=payload)
        assert response.status_code == 422
        assert "raw-secret-test-marker" not in response.text
    assert c.put(path, content=b'{"expected_version":0,"expected_version":1,"manual_label":null,"manual_parent":null}',
                 headers={"content-type":"application/json"}).status_code == 422
    assert c.put(path, content=b"x"*4097,headers={"content-type":"application/json"}).status_code == 413
    assert c.get(path+"?unexpected=1").status_code == 422
    assert c.get(path).json()["version"] == 0


def test_manual_organization_after_narrowed_scan_over_global_budget(store, monkeypatch):
    import shipready.source_index as index
    monkeypatch.setattr(index, "MAX_SOURCE_FILES", 1)
    meta = create()
    full = fetch(meta)
    assert full["inventory"]["not_scanned"] == ["warehouse.py"]
    narrow = fetch(meta, "file:warehouse.py")
    leaf = narrow["nodes"][0]["children"][0]
    row = put(meta, leaf["id"], label="库存入口")
    assert row["version"] == 1
    after = fetch(meta, "feature:"+leaf["id"])
    assert after["nodes"][0]["children"][0]["effective_label"] == "库存入口"
    assert after["scope_resolution"]["paths"] == ["warehouse.py"]


def test_tampered_original_rejected_even_after_human_label(store):
    meta = create()
    _, leaf, _, _ = find(meta)
    put(meta, leaf["id"], label="preserved manual")
    root = projects.snapshot_root(meta["project_id"], meta["revision"])
    (root/"billing.py").write_text("def calculate_invoice():\n    return 9\n")
    with pytest.raises(HTTPException) as e:
        put(meta, leaf["id"], 1, "should not write")
    assert e.value.status_code == 409
