from __future__ import annotations

import base64
import hashlib
import io
import os
from pathlib import Path
import zipfile

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from shipready import v2_projects as projects
from shipready import v6_feature_tree as tree
from shipready.source_index import build_source_index
from shipready.v2_common import request_scope


@pytest.fixture()
def directory(tmp_path, monkeypatch):
    monkeypatch.setenv("SHIPREADY_DATA_DIR", str(tmp_path / "data"))
    return tmp_path


def upload(files):
    return [{"path": p, **({"content_base64": base64.b64encode(v).decode()} if isinstance(v, bytes)
                          else {"content": v})} for p, v in files.items()]


def project(name, files, **kwargs):
    return projects.create_revision({"name": name, "mode": "source", "files": upload(files), **kwargs})


def fetch(meta, scope="all"):
    return tree.get_feature_tree(meta["project_id"], meta["revision"], scope)


def modules(result):
    return {n["path"]: n for n in result["nodes"]}


def leaf(node, sym):
    return next(row for row in node["children"] if any(ref["symbol"] == sym for ref in row["source_refs"]))


def test_generic_fullstack_features_exact_refs_and_scope(directory):
    files = {
        "frontend/src/views/Invoices.vue": """<script setup>
async function createInvoice(){ return 2 }
async function refreshDetail(){ return 3 }
function logout(){ return 4 }
</script>
<template><form id="invoice"><button @click="createInvoice">New</button></form></template>""",
        "backend/routes/invoices.py": """from fastapi import APIRouter
r=APIRouter()
@r.get('/invoices')
def find_invoice():
    return {'count': 1}
@r.post('/invoices')
def create_invoice():
    return {'ok': True}
""",
        "backend2/other.py": "def unrelated():\n    return 17\n",
        "frontend/dist/generated.js": "function misleadingGenerated(){return 8}",
        "frontend/node_modules/evil/index.js": "throw new Error('should be ignored')",
        "tests/test_fake.py": "def real_sounding_implementation(): pass",
        ".env": "do-not-emit-sensitive-value",
        "requirements.txt": "fastapi==0.1",
    }
    meta = project("Invoice demo", files)
    result = fetch(meta)
    assert result["schema"] == tree.SCHEMA
    assert result["project_id"] == meta["project_id"] and result["revision"] == meta["revision"]
    assert result["content_digest"] == meta["content_digest"]
    assert result == fetch(meta)
    by_path = modules(result)
    assert "frontend/dist/generated.js" not in by_path
    assert "frontend/node_modules/evil/index.js" not in by_path
    assert "tests/test_fake.py" not in by_path
    assert "do-not-emit-sensitive-value" not in str(result)
    assert result["capabilities"]["programs_launched"] is False
    assert result["capabilities"]["model_calls"] == 0
    view = by_path["frontend/src/views/Invoices.vue"]
    real = leaf(view, "refreshDetail")
    assert real["source_refs"][0]["start_line"] == 3
    assert real["verified_source"] is True and real["test_status"] == "UNTESTED"
    index = build_source_index(projects.snapshot_root(meta["project_id"], meta["revision"]), meta)
    direct = index.symbols[real["source_ref_ids"][0]]
    assert direct.symbol == "refreshDetail"
    ref = real["source_refs"][0]
    assert ref["source_file_sha256"] == hashlib.sha256(files[view["path"]].encode()).hexdigest()
    assert ref["snippet_hash"] == direct.snippet_hash
    assert "刷新" in real["label"]
    scope = tree.resolve_feature_scope(meta["project_id"], meta["revision"], "feature:" + real["id"])
    assert scope["paths"] == [view["path"]]
    assert scope["source_ref_ids"] == real["source_ref_ids"]
    narrowed = fetch(meta, "feature:" + real["id"])
    assert len(narrowed["nodes"]) == 1 and len(narrowed["nodes"][0]["children"]) == 1
    assert narrowed["nodes"][0]["children"][0]["id"] == real["id"]
    assert set(modules(fetch(meta, "directory:backend"))) == {"backend/routes/invoices.py"}
    assert tree.resolve_feature_scope(meta["project_id"], meta["revision"], "file:" + view["path"])["paths"] == [view["path"]]
    keyword_result = fetch(meta, "text:检查详情刷新")
    assert leaf(modules(keyword_result)[view["path"]], "refreshDetail")["id"] == real["id"]
    assert fetch(meta, "text:zzzimpossiblekeyword")["nodes"] == []
    assert not result["capabilities"]["web_static"]["actual_run"]


def test_desktop_binary_and_unsupported_source_never_execute(directory):
    # A header-only fixture is not a working EXE; it must never be launched
    # or credited with a source line, GUI observation, or verified run.
    fake = bytearray(256)
    fake[:2] = b"MZ"
    fake[60:64] = (64).to_bytes(4, "little")
    fake[64:68] = b"PE\x00\x00"
    fake[68:70] = (0x8664).to_bytes(2, "little")
    meta = project("binary and desktop", {"desktop/utility.exe": bytes(fake), "desktop/readme.exe": b"No PE",
                                        "window.xaml": "<Window></Window>",
                                        "Program.cs": "class Program { static void Main() {} }"})
    payload = fetch(meta)
    assert payload["capabilities"]["desktop"]["status"] == "BLOCKED"
    for path in ("desktop/utility.exe", "desktop/readme.exe", "window.xaml", "Program.cs"):
        node = modules(payload)[path]
        assert node["source_ref_ids"] == [] and node["source_refs"] == []
        assert not node["verified_source"] and node["location"] is None
        assert node["test_status"] == "UNTESTED"
        assert all(not f["verified_source"] and f["location"] is None for f in node["children"])
    observed = modules(payload)["desktop/utility.exe"]["children"][0]["desktop"]
    assert observed["format"] == "PE_HEADER_ONLY"
    assert observed["machine"] == "x64" and observed["observed"] is False
    assert observed["launch_authorized"] is False
    assert modules(payload)["desktop/readme.exe"]["children"][0]["desktop"]["format"] == "UNRECOGNIZED_BINARY"


def test_import_read_only_zip_and_never_execute_unknown_target(directory):
    marker = directory / "IMPORTED_CODE_MUST_NOT_RUN"
    code = "from pathlib import Path\nPath(%r).touch()\ndef calculate_tax(x): return x\n" % str(marker)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("src/main.py", code)
        archive.writestr("package.json", "{\"scripts\":{\"start\":\"touch NEVER_RUN\"}}")
    one = projects.create_revision({"name": "archive", "mode": "source",
                                    "zip_base64": base64.b64encode(buf.getvalue()).decode()})
    first = fetch(one)
    assert leaf(modules(first)["src/main.py"], "calculate_tax")
    assert not marker.exists()
    two = project("duplicate", {"src/main.py": code, "package.json": "{\"scripts\":{\"start\":\"touch NEVER_RUN\"}}"})
    duplicates = fetch(two)["import_feedback"]
    assert duplicates["status"] == "DUPLICATE_SNAPSHOT"
    assert {"project_id": one["project_id"], "revision": one["revision"]} in duplicates["matches"]
    assert projects.read_snapshot_file(one["project_id"], one["revision"], "src/main.py") == code.encode()
    assert not marker.exists()


def test_revision_and_scope_reject_wrong_inputs_without_widening(directory):
    a = project("a", {"main.py": "def run(): return 1"})
    b = projects.create_revision({"mode": "source", "parent_revision": a["revision"],
                                  "files": upload({"main.py": "def run(): return 2"})}, a["project_id"])
    c = project("other", {"main.py": "def run(): return 0"})
    aid = leaf(modules(fetch(a))["main.py"], "run")["id"]
    assert aid != leaf(modules(fetch(b))["main.py"], "run")["id"]
    for scope in ("bad", "file:../outside", "directory:src/../x", "feature:abc", "text:",
                  "file:C:/fake", "file:main.py\x00", "text:" + "x"*201):
        with pytest.raises(HTTPException) as e:
            fetch(a, scope)
        assert e.value.status_code == 422
    for scope in ("file:missing.py", "directory:notthere", "feature:" + aid):
        with pytest.raises(HTTPException) as e:
            fetch(b, scope)
        assert e.value.status_code == 404
    with pytest.raises(HTTPException) as e:
        tree.get_feature_tree(c["project_id"], a["revision"])
    assert e.value.status_code == 404
    with pytest.raises(HTTPException) as e:
        tree.get_feature_tree(a["project_id"], "")
    assert e.value.status_code == 422
    assert fetch(a)["revision"] == a["revision"]


def test_import_and_scan_tamper_fail_closed(directory):
    meta = project("tamper", {"main.py": "def a(): return 1",
                              "dist/skip.js": "let x=1"})
    root = projects.snapshot_root(meta["project_id"], meta["revision"])
    assert fetch(meta)["nodes"]
    # Even excluded builds cannot silently change immutable snapshot identity.
    (root / "dist/skip.js").write_text("let x=2", encoding="utf-8")
    with pytest.raises(HTTPException) as e:
        fetch(meta)
    assert e.value.status_code == 409


def test_bounded_index_scope_expansion_and_excluded_paths(directory, monkeypatch):
    import shipready.source_index as si
    monkeypatch.setattr(si, "MAX_SOURCE_FILES", 1)
    meta = project("large", {"a.py": "def a(): return 1", "b.py": "def b(): return 2",
                             "build/third.py": "def unrelated_generated(): return 9"})
    first = fetch(meta)
    assert first["inventory"]["scanned_files"] == 1
    assert first["inventory"]["not_scanned"] == ["b.py"]
    assert not first["inventory"]["complete"]
    second = fetch(meta, "file:b.py")
    narrowed_leaf = leaf(modules(second)["b.py"], "b")
    assert narrowed_leaf["verified_source"]
    reopened = fetch(meta, "feature:" + narrowed_leaf["id"])
    assert leaf(modules(reopened)["b.py"], "b")["id"] == narrowed_leaf["id"]
    assert reopened["scope_resolution"]["paths"] == ["b.py"]
    skip = fetch(meta, "file:build/third.py")
    assert skip["nodes"] == []
    assert skip["scope_resolution"]["paths"] == ["build/third.py"]
    assert skip["inventory"]["scanned_files"] == 0


def test_ready_offline_static_and_unprobed_loopback(directory):
    meta = project("static", {"index.html": "<h1>Simple</h1><button>hello</button>"}, mode="static")
    out = fetch(meta)
    assert out["capabilities"]["web_static"]["status"] == "RUNNABLE"
    assert out["capabilities"]["web_static"]["actual_run"] is False
    assert modules(out)["index.html"]["capability"] == "RUNNABLE"
    service = projects.create_revision({"name": "service", "mode": "service",
                                        "service":{"base_url": "http://127.0.0.1:54321", "authorized":True}})
    payload = fetch(service)
    assert payload["capabilities"]["backend_api"]["status"] == "UNTESTED"
    assert not payload["capabilities"]["service_probed"]
    assert payload["nodes"][0]["source_refs"] == []


def test_actual_router_contract_and_untrusted_query(directory):
    meta = project("router", {"hello.py": "def welcome(): return 'hello'"})
    app = FastAPI()
    app.include_router(tree.router, prefix="/api/v6")
    client = TestClient(app)
    url = f"/api/v6/projects/{meta['project_id']}/revisions/{meta['revision']}/feature-tree"
    response = client.get(url, params={"scope": "file:hello.py"})
    assert response.status_code == 200
    assert response.json()["scope_resolution"]["paths"] == ["hello.py"]
    assert client.get(url, params={"scope": "all", "project_path": "/etc/passwd"}).status_code == 422
    assert client.get(url + "?scope=all&scope=all").status_code == 422
