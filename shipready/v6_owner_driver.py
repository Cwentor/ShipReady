"""Concrete synthetic-only V6 local owner dispatch.

Runs an explicitly built-in disposable lab, not an imported program.  A
qualified actual owner adapter is deliberately not installed.  Driver receipts
are locally issued observations, never evidence of an actual owner LIVE run or
authorization to execute another program. No public API accepts these objects.
"""
from __future__ import annotations

import asyncio
from contextlib import closing, nullcontext
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
from threading import Thread
from typing import Any
from uuid import uuid4

import httpx
from playwright.async_api import async_playwright

from .observation_contract import canonical, digest_valid, identifier
from .v6_owner_registration import OwnerTaskDispatch, OwnerTaskBinding, TASK_PHASES

SCHEMA = "shipready.v6-synthetic-owner-evidence/v1"
MAX_JSON = 65_536
MAX_PNG = 8 * 1024 * 1024
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
ALIASES = ("target_ref", "role_ref", "environment_ref", "database_ref", "runner_digest", "task_kind")
RACE_PHASES = TASK_PHASES["DETAIL_RACE"]
_PHASES = {
    # first logical id, second id, first status, second status, reorder
    "CTRL_DISTINCT": ("A", "B", 200, 200, False),
    "CTRL_SAME": ("A", "A", 200, 200, False),
    "A_OLD_SUCCESS": ("A", "B", 200, 200, True),
    "A_OLD_FAILURE": ("A", "B", 503, 200, True),
    "S_OLD_SUCCESS": ("A", "A", 200, 200, True),
    "S_OLD_FAILURE": ("A", "A", 503, 200, True),
    "CURRENT_FAILURE": ("A", "B", 200, 503, True),
}


class DriverRefused(ValueError):
    pass


def _require(condition, code):
    if condition is not True:
        raise DriverRefused(code)


def _same(a, b):
    return canonical(a) == canonical(b)


def _hash(raw: bytes) -> str:
    return sha256(raw).hexdigest()


def _private_directory(path: Path):
    if os.name == "nt":
        from . import v6_windows_private as private
        try:return private.private_info(path,directory=True).identity
        except OSError:raise DriverRefused("V6_PRIVATE_DIRECTORY_ACL_UNVERIFIED") from None
    _require(os.name == "posix", "V6_PRIVATE_DIRECTORY_ACL_UNVERIFIED")
    _require(path.is_absolute(), "V6_PRIVATE_DIRECTORY_UNVERIFIED")
    for part in [*reversed(path.parents), path]:
        s = part.lstat()
        _require(stat.S_ISDIR(s.st_mode) and not stat.S_ISLNK(s.st_mode),
                 "V6_PRIVATE_PATH_UNVERIFIED")
    s = path.lstat()
    _require(s.st_uid == os.geteuid() and stat.S_IMODE(s.st_mode) & 0o077 == 0,
             "V6_PRIVATE_DIRECTORY_UNVERIFIED")
    return s.st_dev, s.st_ino


def create_private_synthetic_directory(path: Path) -> Path:
    """Trusted local provisioning of a fresh directory; never repair an existing ACL."""
    if os.name == "nt":
        from . import v6_windows_private as private
        try:return private.create_directory(path)
        except OSError:raise DriverRefused("V6_PRIVATE_DIRECTORY_ACL_UNVERIFIED") from None
    _require(os.name == "posix", "V6_PRIVATE_DIRECTORY_ACL_UNVERIFIED")
    path.mkdir(mode=0o700,exist_ok=False)
    _private_directory(path)
    return path


class _Vault:
    """Append-only local files + process-local issuance allowlist.

    No path comes from an HTTP caller, no external receipt registration.
    Deliberately fails closed after process restart (no durable trusted
    issuance registry is installed). A private trusted directory is required;
    no adversarial shared-directory claim.
    """
    def __init__(self, root: Path):
        self.root = root
        self.identity = _private_directory(root)
        self._issued = {}

    def _check(self):
        _require(_private_directory(self.root) == self.identity, "V6_VAULT_MOVED")

    def _write(self, name, raw):
        self._check()
        if os.name == "nt":
            from . import v6_windows_private as private
            private.write_exclusive(self.root / name,raw,expected_parent_identity=self.identity)
            self._check()
            return
        fd = os.open(self.root / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                     getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "wb") as file:
            file.write(raw)
            file.flush()
            os.fsync(file.fileno())
        self._check()

    def _read(self, name, bound):
        self._check()
        p = self.root / name
        if os.name == "nt":
            from . import v6_windows_private as private
            raw,_=private.read_bounded(p,bound,expected_parent_identity=self.identity)
            self._check()
            return raw
        before = p.lstat()
        def valid(s):
            return (stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and s.st_uid == os.geteuid()
                    and stat.S_IMODE(s.st_mode) & 0o077 == 0 and 0 < s.st_size <= bound)
        _require(valid(before), "V6_EVIDENCE_FILE_INVALID")
        fd = os.open(p, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as file:
            first = os.fstat(file.fileno())
            _require(valid(first) and (first.st_dev, first.st_ino) == (before.st_dev, before.st_ino),
                     "V6_EVIDENCE_FILE_CHANGED")
            raw = file.read(bound + 1)
            last = os.fstat(file.fileno())
        after = p.lstat()
        identity = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
        _require(identity(before) == identity(first) == identity(last) == identity(after)
                 and len(raw) == first.st_size, "V6_EVIDENCE_FILE_CHANGED")
        self._check()
        return raw

    def issue(self, doc, png):
        eid = "v6e_" + uuid4().hex
        _require(type(png) is bytes and len(png) <= MAX_PNG and png.startswith(PNG_MAGIC),
                 "V6_SCREENSHOT_INVALID")
        image = {"sha256": _hash(png), "bytes": len(png), "kind": "screenshot"}
        final = {**doc, "evidence_id": eid, "screenshot": image}
        raw = canonical(final)
        _require(len(raw) <= MAX_JSON, "V6_EVIDENCE_LIMIT")
        self._write(eid + ".png", png)
        self._write(eid + ".json", raw)
        digest = _hash(raw)
        self._issued[eid] = digest
        return {"evidence_id": eid, "evidence_digest": digest}

    def resolve(self, ref):
        try:
            if type(ref) is not dict or set(ref) != {"evidence_id", "evidence_digest"}:
                return None
            eid, checksum = ref["evidence_id"], ref["evidence_digest"]
            if type(eid) is not str or not re.fullmatch("v6e_[0-9a-f]{32}", eid) or not digest_valid(checksum):
                return None
            if self._issued.get(eid) != checksum:
                return None
            raw = self._read(eid + ".json", MAX_JSON)
            if _hash(raw) != checksum:
                return None
            doc = json.loads(raw)
            if canonical(doc) != raw or doc.get("evidence_id") != eid:
                return None
            image = self._read(eid + ".png", MAX_PNG)
            if doc["screenshot"] != {"sha256": _hash(image), "bytes": len(image), "kind": "screenshot"} or not image.startswith(PNG_MAGIC):
                return None
            return doc, image
        except (ValueError, TypeError, KeyError, OSError, RecursionError):
            return None


class _Lab:
    """Our own finite lab; local only. No uploaded scripts or user records."""
    def __init__(self, root: Path, variant: str, *, expected_root=None):
        _require(variant in ("fixed", "fault"), "V6_FIXTURE_VARIANT_UNSUPPORTED")
        self.root, self.variant = root, variant
        self.db = root / "detail.sqlite3"
        _require(not self.db.exists(), "V6_FIXTURE_FRESH_STORE_REQUIRED")
        if os.name == "nt":
            from . import v6_windows_private as private
            # SQLite must not create an inherited-ACL database and then have
            # its permissions repaired after data exists. Create empty under
            # the strict protected descriptor, then open this disposable DB.
            self.root_identity = _private_directory(root)
            _require(expected_root is not None and self.root_identity==expected_root,"V6_READBACK_DIRECTORY_CHANGED")
            empty=private.write_exclusive(self.db,b"",expected_parent_identity=self.root_identity)
            _require(_private_directory(root)==self.root_identity,"V6_READBACK_DIRECTORY_CHANGED")
        guard=private.hold_private_file(self.db,writable=True,expected_parent_identity=self.root_identity,expected_file_identity=empty.identity) if os.name=="nt" else nullcontext()
        with guard, closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("PRAGMA journal_mode=DELETE")
            conn.execute("CREATE TABLE detail (object_id TEXT, generation INTEGER, value TEXT, PRIMARY KEY(object_id,generation))")
            conn.executemany("INSERT INTO detail VALUES (?,?,?)", [
                ("A", 1, "A-110"), ("A", 2, "A-190"), ("B", 2, "B-231")])
        if os.name == "nt":
            from . import v6_windows_private as private
            raw,info=private.read_bounded(self.db,1024*1024,minimum=100,expected_parent_identity=self.root_identity,expected_file_identity=empty.identity)
            _require(info.identity==empty.identity and _private_directory(root)==self.root_identity,
                     "V6_READBACK_STORE_CHANGED")
            self.db_identity=info.identity
            self.store_initial_digest=_hash(raw)
            self._check_windows_store()
        else:
            os.chmod(self.db, 0o600)
            before = self.db.lstat()
            self.db_identity = before.st_dev, before.st_ino
            self.root_identity = _private_directory(root)
            self.store_initial_digest = _hash(self.db.read_bytes())
        self.phase = None
        self.calls = []
        lab = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                if self.path == "/":
                    raw = lab.html().encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                else:
                    match = re.fullmatch(r"/detail/([AB])/([12])", self.path)
                    if match is None or lab.phase not in _PHASES:
                        self.send_error(404)
                        return
                    first, second, s1, s2, _ = _PHASES[lab.phase]
                    obj, gen = match[1], int(match[2])
                    if obj != (first if gen == 1 else second):
                        self.send_error(404)
                        return
                    status = s1 if gen == 1 else s2
                    lab.calls.append((obj, gen, status))
                    value = None
                    if status == 200:
                        if os.name == "nt":
                            from . import v6_windows_private as private
                            lab._check_windows_store()
                        guard=private.hold_private_file(lab.db,expected_parent_identity=lab.root_identity,expected_file_identity=lab.db_identity) if os.name=="nt" else nullcontext()
                        db_location=lab.db.as_uri()+"?mode=ro" if os.name=="nt" else lab.db
                        with guard, closing(sqlite3.connect(db_location,uri=os.name=="nt")) as conn:
                            row = conn.execute("SELECT value FROM detail WHERE object_id=? AND generation=?",
                                               (obj, gen)).fetchone()
                            value = row[0]
                    raw = canonical({"value": value})
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.origin = f"http://127.0.0.1:{self.server.server_port}"

    def html(self):
        # Fixture's deliberate fault is legacy ID-only protection; same-ID
        # stale successes/failures and distinct stale errors may overwrite UI.
        guard = "if (sel.textContent!==id || g!==generation) return;" if self.variant == "fixed" else "if (response.ok && sel.textContent!==id) return;"
        return """<!doctype html><meta charset=utf-8><title>Synthetic detail race</title>
<style>body{font:17px system-ui;background:#edf1f7;color:#24324b;margin:30px}main{background:white;padding:28px;border-radius:18px;max-width:610px}
button{font:inherit;padding:.65em 1.1em}dl{display:grid;grid-template-columns:160px 1fr}dt,dd{padding:.6em;margin:0}dd{font-weight:bold}</style>
<main><h1>Isolated synthetic vehicle detail</h1><p>Controlled HTTP response ordering · no real owner data</p>
<button data-testid="choose-A" onclick="pick('A')">Select A</button>
<button data-testid="choose-B" onclick="pick('B')">Select B</button>
<dl><dt>Selected</dt><dd data-testid="selected"></dd><dt>Value</dt><dd data-testid="value"></dd>
<dt>Error</dt><dd data-testid="error"></dd><dt>Settled</dt><dd data-testid="settled">0</dd></dl></main>
<script>
const sel=document.querySelector('[data-testid=selected]'), val=document.querySelector('[data-testid=value]'),
err=document.querySelector('[data-testid=error]'), settled=document.querySelector('[data-testid=settled]');
let generation=0, done=0;
async function pick(id){const g=++generation;sel.textContent=id;val.textContent='';err.textContent='';
try {const response=await fetch('/detail/'+id+'/'+g);const data=await response.json();""" + guard + """
if(response.ok){val.textContent=data.value;err.textContent='';}
else{val.textContent='';err.textContent='HTTP '+response.status;}
}finally{settled.textContent=++done;}}
</script>"""

    def _check_windows_store(self):
        from . import v6_windows_private as private
        _require(_private_directory(self.root)==self.root_identity,"V6_READBACK_DIRECTORY_CHANGED")
        for suffix in ("-wal","-shm","-journal"):
            _require(not os.path.lexists(str(self.db)+suffix),"V6_READBACK_SIDECAR_UNSUPPORTED")
        try:raw,info=private.read_bounded(self.db,1024*1024,minimum=100,expected_parent_identity=self.root_identity,expected_file_identity=self.db_identity)
        except OSError:raise DriverRefused("V6_READBACK_STORE_CHANGED") from None
        _require(info.identity==self.db_identity and raw[:16]==b"SQLite format 3\x00"
                 and raw[18:20]==b"\x01\x01" and _hash(raw)==self.store_initial_digest
                 and _private_directory(self.root)==self.root_identity,"V6_READBACK_STORE_CHANGED")
        for suffix in ("-wal","-shm","-journal"):
            _require(not os.path.lexists(str(self.db)+suffix),"V6_READBACK_SIDECAR_UNSUPPORTED")

    def independent_read(self, obj, generation):
        # Read-only separate DB connection, no service return or browser value.
        # Only a known fixture-owned fresh, static DELETE-mode store. Never
        # open owner stores, no WAL/sidecars or immutable=1.
        def check():
            if os.name=="nt":
                self._check_windows_store()
                return
            _require(_private_directory(self.root) == self.root_identity, "V6_READBACK_DIRECTORY_CHANGED")
            s = self.db.lstat()
            _require(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and
                     (s.st_dev, s.st_ino) == self.db_identity and 100 <= s.st_size <= 1024*1024,
                     "V6_READBACK_STORE_CHANGED")
            for suffix in ("-wal", "-shm", "-journal"):
                _require(not os.path.lexists(str(self.db) + suffix), "V6_READBACK_SIDECAR_UNSUPPORTED")
            raw = self.db.read_bytes()
            _require(raw[:16] == b"SQLite format 3\x00" and raw[18:20] == b"\x01\x01"
                     and _hash(raw) == self.store_initial_digest, "V6_READBACK_STORE_CHANGED")
        check()
        if os.name=="nt":
            from . import v6_windows_private as private
        guard=private.hold_private_file(self.db,expected_parent_identity=self.root_identity,expected_file_identity=self.db_identity) if os.name=="nt" else nullcontext()
        with guard, closing(sqlite3.connect(self.db.as_uri()+"?mode=ro", uri=True, timeout=1)) as conn:
            conn.execute("PRAGMA query_only=ON")
            conn.execute("PRAGMA trusted_schema=OFF")
            conn.execute("PRAGMA temp_store=MEMORY")
            conn.execute("BEGIN")
            rows = conn.execute("SELECT value FROM main.detail WHERE object_id=? AND generation=? LIMIT 2",
                                (obj, generation)).fetchall()
            conn.rollback()
        check()
        _require(len(rows) == 1 and isinstance(rows[0][0], str), "V6_READBACK_MISSING")
        return {"source_kind": "independent_fixture_database_read", "object": obj,
                "generation": generation, "value": rows[0][0], "record_count": 1,
                "store_sha256": self.store_initial_digest, "read_only": True}

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)


class SyntheticOwnerTaskDriver:
    """A finite trusted-startup adapter, only built-in fixture DETAIL_RACE.

    SAME_ID_DELAYED_RESPONSE uses the same actual single-phase path.
    ORDINARY_JOURNEY and LIVE are explicitly refused by this adapter.
    A fresh private directory and one run are required; root can independently
    re-read exact receipt/image bytes through verify/image_bytes while active.
    """
    def __init__(self, private_dir: Path, *, expected_scope: dict, expected_aliases: dict,
                 chromium_executable: Path, variant: str = "fixed"):
        startup_root=_private_directory(private_dir)
        _require(set(expected_aliases) == set(ALIASES) and expected_aliases["task_kind"] in
                 ("DETAIL_RACE", "SAME_ID_DELAYED_RESPONSE"), "V6_SYNTHETIC_TASK_UNSUPPORTED")
        from .v6_owner_registration import OwnerTaskScope
        self.scope = OwnerTaskScope.parse(expected_scope)
        self.aliases = dict(expected_aliases)
        _require(chromium_executable.is_absolute() and chromium_executable.is_file(),
                 "V6_SANDBOX_BROWSER_UNAVAILABLE")
        self.chromium = chromium_executable
        self.vault = _Vault(private_dir)
        if os.name=="nt":
            _require(self.vault.identity==startup_root,"V6_VAULT_MOVED")
        self.lab = _Lab(private_dir, variant, expected_root=startup_root if os.name=="nt" else None)
        self._run_id = None
        self._binding = None
        self._refs = []
        self._closed = False
        self._busy = False
        self._failed = False

    def _authorize(self, dispatch):
        _require(type(dispatch) is OwnerTaskDispatch and type(dispatch.binding) is OwnerTaskBinding,
                 "V6_DISPATCH_UNVERIFIED")
        b = dispatch.binding
        _require(not self._closed and not self._busy and not self._failed and b.mode == "SYNTHETIC"
                 and b.scope == self.scope and _same({k: getattr(b,k) for k in ALIASES}, self.aliases)
                 and identifier(dispatch.run_id) and dispatch.phase_index == len(self._refs)+1
                 and dispatch.phase_index <= len(b.phases) and b.phases[dispatch.phase_index-1] == dispatch.phase,
                 "V6_DISPATCH_SCOPE_UNVERIFIED")
        if self._run_id is not None:
            _require(self._run_id == dispatch.run_id and self._binding == b, "V6_DISPATCH_SCOPE_UNVERIFIED")
        dispatch.recheck()
        if os.name=="nt":self.lab._check_windows_store()
        self._run_id, self._binding = dispatch.run_id, b

    async def __call__(self, dispatch: OwnerTaskDispatch):
        self._authorize(dispatch)
        self._busy = True
        try:
            result, image = await asyncio.wait_for(self._race(dispatch), timeout=25)
            dispatch.recheck()
            doc = {"schema": SCHEMA, "mode": "SYNTHETIC_REFERENCE_ONLY",
                   "formal_owner_live": False, "independent_execution_verified": False,
                   "business_verdict": "UNKNOWN", "registration_id": dispatch.binding.registration_id,
                   "scope": self.scope.as_dict(), "run_id": dispatch.run_id,
                   "approval_digest": dispatch.binding.approval_digest,
                   "qualification_digest": dispatch.binding.qualification_digest,
                   "runner_digest": dispatch.binding.runner_digest,
                   "phase": dispatch.phase, "phase_index": dispatch.phase_index,
                   "previous_ref": self._refs[-1] if self._refs else None,
                   "fixture_variant": self.lab.variant, **result}
            ref = self.vault.issue(doc, image)
            self._refs.append(ref)
            return dict(ref)
        except BaseException:
            self._failed = True
            raise
        finally:
            self._busy = False

    async def _race(self, d):
        first, second, status1, status2, reorder = _PHASES[d.phase]
        d.recheck()
        self.lab.phase = d.phase
        self.lab.calls.clear()
        timeline = []
        page_id = "pg_" + uuid4().hex
        operation_id = "op_" + uuid4().hex
        clock_id = "clk_" + uuid4().hex
        console_counts = {"error": 0, "warning": 0, "other": 0}
        started = asyncio.Event()
        held = asyncio.Event()
        request_ids = {}
        returned = []
        violations = []
        seq = lambda: len(timeline) + 1

        async with async_playwright() as p:
            d.recheck()
            browser = await p.chromium.launch(executable_path=str(self.chromium), chromium_sandbox=True,
                                              args=["--disable-background-networking", "--disable-component-update"])
            try:
                d.recheck()
                context = await browser.new_context(offline=True, service_workers="block",
                                                    viewport={"width": 980, "height": 660})
                async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=3) as upstream:
                    async def handle(route):
                        try:
                            d.recheck()
                            req = route.request
                            url = req.url
                            prefix = self.lab.origin
                            path = url[len(prefix):] if url.startswith(prefix + "/") else None
                            valid = {"/", f"/detail/{first}/1", f"/detail/{second}/2"}
                            if req.method != "GET" or path not in valid:
                                violations.append("UNAPPROVED_REQUEST_BLOCKED")
                                await route.abort()
                                return
                            if path == "/":
                                gen = None
                            else:
                                gen = int(path[-1])
                                if gen in request_ids:
                                    violations.append("DUPLICATE_REQUEST")
                                    await route.abort()
                                    return
                                rid = "req_" + uuid4().hex
                                request_ids[gen] = rid
                                timeline.append({"seq": seq(), "kind": "request", "request_id": rid,
                                                 "object": path.split("/")[2], "generation": gen, "method": "GET"})
                            d.recheck()
                            if os.name=="nt":self.lab._check_windows_store()
                            response = await upstream.get(prefix + path)
                            _require(not response.is_redirect and len(response.content) <= MAX_JSON,
                                     "V6_RESPONSE_INVALID")
                            if gen is not None:
                                timeline.append({"seq": seq(), "kind": "upstream_response_received",
                                                 "request_id": request_ids[gen], "generation": gen,
                                                 "status_code": response.status_code, "controlled_fixture_response": True})
                            if gen == 1:
                                started.set()
                                if reorder:
                                    await held.wait()
                            d.recheck()
                            await route.fulfill(status=response.status_code, body=response.content,
                                                content_type="text/html; charset=utf-8" if gen is None else "application/json")
                            if gen is not None:
                                returned.append(gen)
                                timeline.append({"seq": seq(), "kind": "browser_response_fulfilled", "request_id": request_ids[gen],
                                                 "generation": gen, "status_code": response.status_code,
                                                 "controlled_fixture_response": True})
                        except BaseException:
                            violations.append("REQUEST_RECHECK_OR_FORWARD_FAILED")
                            try:
                                await route.abort()
                            except Exception:
                                pass
                    await context.route("**/*", handle)
                    async def block_socket(ws):
                        violations.append("UNAPPROVED_WEBSOCKET_BLOCKED")
                        await ws.close()
                    await context.route_web_socket("**/*", block_socket)
                    d.recheck()
                    page = await context.new_page()
                    def console(message):
                        kind = message.type if message.type in ("error","warning") else "other"
                        console_counts[kind] = min(1000, console_counts[kind] + 1)
                    page.on("console", console)
                    d.recheck()
                    await page.goto(self.lab.origin + "/", wait_until="domcontentloaded", timeout=5000)
                    d.recheck()
                    timeline.append({"seq": seq(), "kind": "user_action", "action": "SELECT", "object": first})
                    await page.get_by_test_id("choose-" + first).click(timeout=5000)
                    await asyncio.wait_for(started.wait(), timeout=5)
                    if not reorder:
                        d.recheck()
                        await page.wait_for_function("document.querySelector('[data-testid=settled]').textContent==='1'", timeout=5000)
                    d.recheck()
                    timeline.append({"seq": seq(), "kind": "user_action", "action": "SELECT", "object": second})
                    await page.get_by_test_id("choose-" + second).click(timeout=5000)
                    if reorder:
                        d.recheck()
                        await page.wait_for_function("document.querySelector('[data-testid=settled]').textContent==='1'", timeout=5000)
                        d.recheck()
                        held.set()
                    d.recheck()
                    await page.wait_for_function("document.querySelector('[data-testid=settled]').textContent==='2'", timeout=5000)
                    # Ensure actual response handler completion is observed (not
                    # infer network BUSY from visual DOM timing).
                    for _ in range(100):
                        if len(returned) == 2:
                            break
                        await asyncio.sleep(.01)
                    d.recheck()
                    dom = {}
                    for field in ("selected","value","error","settled"):
                        d.recheck()
                        dom[field] = await page.get_by_test_id(field).inner_text(timeout=5000)
                    _require(not violations and set(request_ids) == {1,2} and returned == ([2,1] if reorder else [1,2])
                             and self.lab.calls == [(first,1,status1),(second,2,status2)], "V6_TRACE_INCOMPLETE")
                    _require(dom["selected"] in ("A","B") and dom["value"] in ("","A-110","A-190","B-231")
                             and dom["error"] in ("","HTTP 503") and dom["settled"] == "2", "V6_DOM_UNEXPECTED")
                    timeline.append({"seq": seq(), "kind": "dom_observed", **dom})
                    d.recheck()
                    independent = self.lab.independent_read(second,2)
                    timeline.append({"seq": seq(), "kind": "independent_readback", "object": second, "generation": 2})
                    expected = {"selected": second, "value": independent["value"] if status2 == 200 else "",
                                "error": "" if status2 == 200 else "HTTP 503", "settled": "2"}
                    comparison = "MATCH" if dom == expected else "MISMATCH"
                    d.recheck()
                    png = await page.screenshot(type="png", timeout=5000)
                    return {"source_kind": "actual_sandbox_browser_observation", "completeness": "COMPLETE",
                            "request_order": list(request_ids), "response_fulfillment_order": returned,
                            "page_id": page_id, "operation_id": operation_id, "clock_id": clock_id,
                            "timeline": [{**event,"page_id":page_id,"operation_id":operation_id,"clock_id":clock_id} for event in timeline],
                            "console_counts": console_counts, "actual_dom": dom,
                            "independent_readback": independent, "expected_fixture_dom": expected,
                            "fixture_comparison": comparison,
                            "limitations": ["SYNTHETIC_CONTROL_ONLY","CONTROLLED_RESPONSE_ORDER",
                                            "NOT_ACTUAL_OWNER_OR_SOURCE_CAUSAL_PROOF"]}, png
            finally:
                held.set()
                await browser.close()

    def _verified(self, ref, *, binding, run_id, phase, phase_index):
        if (type(binding) is not OwnerTaskBinding or binding.mode != "SYNTHETIC" or binding != self._binding
                or self._run_id != run_id or type(phase_index) is not int or
                not 1 <= phase_index <= len(self._refs) or binding.phases[phase_index-1] != phase
                or ref != self._refs[phase_index-1]):
            return None
        # Re-read chain bytes, including original screenshots, every time.
        prior = None
        result = None
        for index, issued in enumerate(self._refs[:phase_index], 1):
            result = self.vault.resolve(issued)
            if result is None:
                return None
            doc, _ = result
            exact = {"schema": SCHEMA, "mode": "SYNTHETIC_REFERENCE_ONLY",
                     "formal_owner_live": False, "independent_execution_verified": False,
                     "business_verdict": "UNKNOWN", "registration_id": binding.registration_id,
                     "scope": binding.scope.as_dict(), "run_id": run_id,
                     "approval_digest": binding.approval_digest, "qualification_digest": binding.qualification_digest,
                     "runner_digest": binding.runner_digest, "phase": binding.phases[index-1],
                     "phase_index": index, "previous_ref": prior}
            if any(not _same(doc.get(k), v) for k,v in exact.items()):
                return None
            prior = issued
        return result

    def verify(self, ref, *, binding, run_id, phase, phase_index):
        result = self._verified(ref, binding=binding, run_id=run_id, phase=phase, phase_index=phase_index)
        return result[0] if result is not None else None

    def image_bytes(self, ref, *, binding, run_id, phase, phase_index):
        result = self._verified(ref, binding=binding, run_id=run_id, phase=phase, phase_index=phase_index)
        return result[1] if result is not None else None

    async def aclose(self):
        if not self._closed:
            self._closed = True
            await asyncio.to_thread(self.lab.close)
