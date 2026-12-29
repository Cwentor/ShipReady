from __future__ import annotations

import asyncio
import io
import json
import stat
import struct
import zipfile

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from shipready import v2_projects as projects
from shipready import v61_smart_import as smart
from shipready.v2_common import data_dir

PREVIEW = "/api/v6/projects/smart-import-preflight"
COMMIT = "/api/v6/projects/smart-import"
PARAMS = {"name": "smart fixture", "mode": "source"}
ZIP = {"Content-Type": "application/zip"}
FILES = {"Content-Type": "application/x-shipready-files"}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SHIPREADY_DATA_DIR", str(tmp_path / "data"))
    app = FastAPI()
    app.include_router(smart.router, prefix="/api/v6")
    app.include_router(projects.router, prefix="/api/v2")
    with TestClient(app) as c:
        yield c


def assert_clean():
    stage = data_dir() / "v2_projects" / "staging"
    assert not stage.exists() or not list(stage.iterdir())


def frames(rows):
    body = bytearray()
    for path, contents in rows:
        metadata = json.dumps({"path": path, "size": len(contents)}, ensure_ascii=False).encode()
        body += struct.pack(">I", len(metadata)) + metadata + contents
    return bytes(body + b"\0\0\0\0")


def archive(rows, compression=zipfile.ZIP_DEFLATED):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression) as z:
        for path, body in rows:
            z.writestr(path, body)
    return out.getvalue()


def inspect(client, raw, headers=FILES, params=PARAMS, url=PREVIEW):
    return client.post(url, content=raw, headers=headers, params=params)


def commit(client, raw, digest, headers=FILES, allow=False, params=PARAMS, url=COMMIT):
    return client.post(url, content=raw, headers=headers,
                       params={**params, "content_digest": digest, "allow_duplicate": str(allow).lower()})


def test_streaming_folder_prefilter_before_retained_limits_and_duplicate_gate(client):
    rows = [(f"node_modules/dependency{i}/x.js", b"") for i in range(12001)]
    rows += [("src/main.py", b"def total(): return 1\n"),
             (".env", b"private-marker-must-not-appear"), ("database.sqlite3-wal", b"PRIVATE-WAL"),
             ("app.log.1", b"PRIVATE-LOG"), ("frontend/dist/index.html", b"build")]
    raw = frames(rows)
    preview = inspect(client, raw)
    assert preview.status_code == 200, preview.text
    proof = preview.json()
    screening = proof["screening"]
    assert screening["outer_entries"] == 12006 and screening["retained_files"] == 1
    assert screening["ignored_files"] == 12005 and screening["ignored_paths_truncated"]
    assert screening["secret_content_scanned"] is False and "private-marker-must-not-appear" not in preview.text
    assert projects.list_projects() == []; assert_clean()
    created = commit(client, raw, proof["content_digest"])
    assert created.status_code == 201, created.text
    revision = created.json()
    assert revision["files"] == [{"path": "src/main.py", "size": 22,
                                  "sha256": __import__("hashlib").sha256(rows[-5][1]).hexdigest()}]
    assert len(revision["ignored"]) == smart.MAX_IGNORE_SAMPLE
    assert revision["smart_import"] == screening
    assert projects.read_snapshot_file(revision["project_id"], revision["revision"], "src/main.py") == rows[-5][1]
    duplicate = inspect(client, raw).json()
    assert duplicate["status"] == "DUPLICATE_SNAPSHOT"
    assert duplicate["duplicate_matches"][0]["revision"] == revision["revision"]
    assert commit(client, raw, proof["content_digest"]).status_code == 409
    assert commit(client, raw, proof["content_digest"], allow=True).status_code == 201
    assert len(projects.list_projects()) == 2; assert_clean()


def test_raw_large_zip_nested_candidate_and_no_outer_payload_retained(client):
    inner = archive([("src/main.py", b"def f(): return 1"), ("logs/private.log", b"NOT-RETAINED"), (".env", b"SECRET")])
    raw = archive([("release/project-source.zip", inner),
                   ("release/npm-cache/blob", b"x" * (25 * smart.MIB)),
                   ("release/old.sqlite3", b"DB")], zipfile.ZIP_STORED)
    assert len(raw) > projects.MAX_ZIP_BYTES
    preview = inspect(client, raw, ZIP)
    assert preview.status_code == 200, preview.text
    proof = preview.json(); scan = proof["screening"]
    assert scan["selection"] == "nested_source_zip" and scan["nested_archive_path"] == "release/project-source.zip"
    assert scan["outer_entries"] == 3 and scan["outer_files_not_selected"] == 2
    assert scan["retained_files"] == 1 and scan["ignored_files"] == 2
    assert not proof["source_persisted"] and not proof["actual_run"]
    assert "NOT-RETAINED" not in preview.text and "SECRET" not in preview.text
    assert projects.list_projects() == []; assert_clean()
    final = commit(client, raw, proof["content_digest"], ZIP)
    assert final.status_code == 201, final.text
    assert [f["path"] for f in final.json()["files"]] == ["src/main.py"]
    assert_clean()


def test_changed_bytes_append_and_old_import_compatibility(client):
    old = projects.create_revision({"name": "smart fixture", "mode": "source",
                                    "files": [{"path": "src/a.py", "content": "old"}]})
    params = {"name": old["name"], "mode": "source", "parent_revision": old["revision"]}
    base = f'/api/v6/projects/{old["project_id"]}/revisions/'
    raw = frames([("src/a.py", b"new")])
    p = inspect(client, raw, params=params, url=base+"smart-import-preflight")
    assert p.status_code == 200, p.text
    digest = p.json()["content_digest"]
    assert commit(client, frames([("src/a.py", b"changed")]), digest, params=params, url=base+"smart-import").status_code == 409
    result = commit(client, raw, digest, params=params, url=base+"smart-import")
    assert result.status_code == 201, result.text
    assert result.json()["parent_revision"] == old["revision"]
    assert inspect(client, raw, params=params, url=base+"smart-import-preflight").status_code == 409
    assert projects.read_snapshot_file(old["project_id"], old["revision"], "src/a.py") == b"old"
    assert len(projects.list_revisions(old["project_id"])) == 2; assert_clean()


@pytest.mark.parametrize("rows", [
    [("node_modules/../escape", b"")],
    [("src/A.py", b"x"), ("src/a.py", b"y")],
    [("src/x", b"x"), ("src/x/y", b"y")],
    [("C:/escape", b"x")],
    [("NUL.txt", b"x")],
])
def test_bad_folder_paths_even_ignored(client, rows):
    assert inspect(client, frames(rows)).status_code == 422
    assert projects.list_projects() == []; assert_clean()


def test_bad_zip_paths_links_and_nested_ambiguity(client):
    symlink = zipfile.ZipInfo("linked")
    symlink.create_system = 3
    symlink.external_attr = (stat.S_IFLNK | 0o777) << 16
    payloads = [
        archive([("node_modules/../escape", b"x")]),
        archive([(symlink, b"actual")]),
        archive([("src/a.py", b"x"), ("src/A.py", b"y")]),
        archive([("a-source.zip", archive([("one.py", b"a")])), ("b-source.zip", archive([("two.py", b"b")]))]),
        archive([("a-source.zip", archive([("b-source.zip", archive([("two.py", b"b")]))]))]),
        archive([("x.py", b"x")]) + b"APPENDED",
    ]
    for raw in payloads:
        assert inspect(client, raw, ZIP).status_code == 422
        assert_clean()
    assert projects.list_projects() == []


def test_retained_limit_compression_filter_and_static_asset(client, monkeypatch):
    bomb = archive([("src/data.txt", b"a" * (2*smart.MIB))])
    assert inspect(client, bomb, ZIP).status_code == 413
    monkeypatch.setattr(projects, "MAX_FILE_BYTES", 16)
    assert inspect(client, frames([("src/x.py", b"1"*17)])).status_code == 413
    assert inspect(client, archive([("src/x.py", b"1"*17)]), ZIP).status_code == 413
    static = archive([("build/index.html", b"<h1>hi</h1>"),("docs/readme.txt", b"hi")])
    s = inspect(client, static, ZIP, {**PARAMS, "mode":"static"})
    assert s.status_code == 200 and s.json()["screening"]["retained_files"] == 2
    assert s.json()["can_run_hint"] is True
    assert inspect(client, static, ZIP).json()["screening"]["retained_files"] == 1
    assert_clean()


def test_bad_frame_and_http_limit(client, monkeypatch):
    valid = frames([("main.py", b"x")])
    for body in [valid[:-1], valid+b"x", b"\0\0\0\x01{", b"\0\x01\0\0", b""]:
        assert inspect(client, body).status_code in (413,422)
        assert_clean()
    assert inspect(client, valid, {"Content-Type":"application/json"}).status_code == 415
    assert inspect(client, valid, params={**PARAMS, "path":"C:/foo"}).status_code == 422
    assert commit(client, valid, "not-a-hash").status_code == 422
    monkeypatch.setattr(smart, "FOLDER_UPLOAD_LIMIT", 8)
    assert inspect(client, valid).status_code == 413
    assert_clean()


def request_from(receive):
    scope = {"type":"http", "asgi":{"version":"3.0"}, "method":"POST",
             "path": PREVIEW, "query_string": b"name=drop&mode=source",
             "headers":[(b"content-type",b"application/x-shipready-files")],
             "scheme":"http", "server":("localhost",80), "client":("localhost",1)}
    return Request(scope, receive)


def test_disconnect_timeout_actual_chunk_limit_and_busy_cleanup(client, monkeypatch):
    async def run_bad(receive, expected):
        with pytest.raises(HTTPException) as exc:
            await smart._upload(request_from(receive), None, False)
        assert exc.value.status_code == expected
        assert_clean()
    messages = iter([{"type":"http.request","body":b"abcd","more_body":True},
                     {"type":"http.disconnect"}])
    async def disconnected(): return next(messages)
    asyncio.run(run_bad(disconnected, 400))
    monkeypatch.setattr(smart,"UPLOAD_TIMEOUT_SECONDS",0.01)
    async def delayed():
        await asyncio.sleep(0.25)
        return {"type":"http.request","body":b"abcd","more_body":False}
    asyncio.run(run_bad(delayed,408))
    monkeypatch.setattr(smart,"UPLOAD_TIMEOUT_SECONDS",1)
    monkeypatch.setattr(smart,"FOLDER_UPLOAD_LIMIT",8)
    async def large(): return {"type":"http.request","body":b"123456789","more_body":False}
    asyncio.run(run_bad(large,413))
    assert smart._UPLOAD_SLOTS.acquire(False)
    assert smart._UPLOAD_SLOTS.acquire(False)
    try:
        asyncio.run(run_bad(large,429))
    finally:
        smart._UPLOAD_SLOTS.release()
        smart._UPLOAD_SLOTS.release()
    assert projects.list_projects()==[]; assert_clean()



def test_wrapped_root_marker_matches_directory_and_preserves_duplicate_gate(client):
    paths = [("package.json", b'{"name":"neutral-fixture"}'),
             ("src/main.js", b"export const total=5"),
             ("docs/readme.md", b"usage")]
    raw_folder = frames(paths)
    folder = inspect(client, raw_folder).json()
    a = commit(client, raw_folder, folder["content_digest"])
    assert a.status_code == 201
    nested = archive([("wrapper/"+path, content) for path, content in paths])
    wrapped_zip = archive([("release/project-source.zip", nested)])
    p = inspect(client, wrapped_zip, ZIP)
    assert p.status_code == 200, p.text
    proof = p.json()
    assert proof["content_digest"] == folder["content_digest"]
    assert proof["status"] == "DUPLICATE_SNAPSHOT"
    assert proof["screening"]["stripped_root_prefix"] == "wrapper"
    assert commit(client, wrapped_zip, proof["content_digest"], ZIP).status_code == 409
    actual = commit(client, wrapped_zip, proof["content_digest"], ZIP, allow=True)
    assert actual.status_code == 201
    assert actual.json()["files"] == a.json()["files"]
    assert_clean()


def test_no_stripping_semantic_or_unmarked_root(client):
    for first, paths in (
            ("src", [("src/package.json", b"{}"), ("src/main.js", b"x")]),
            ("one", [("one/main.py", b"x"), ("one/worker.py", b"y")])):
        raw = archive(paths)
        proof = inspect(client, raw, ZIP).json()
        assert proof["screening"]["stripped_root_prefix"] is None
        actual = commit(client, raw, proof["content_digest"], ZIP)
        assert actual.status_code == 201
        assert all(item["path"].startswith(first+"/") for item in actual.json()["files"])
    assert_clean()
