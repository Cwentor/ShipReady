"""Offline QA only, for an isolated, local AutoTest disposable database.

The pre-qualified controller owns the exclusive store and key. No HTTP input,
credentials, remote path, business status, LIVE registration or admin
operation is supported. This prototype requires a committed rollback-mode
SQLite database with no journal/WAL/SHM sidecars at each capture. WAL mode
is deliberately refused: even SQLite mode=ro may create/write shared-memory
sidecars. This is not a substitute for external isolation/ACL qualification
or hostile filesystem race protection.
"""
from contextlib import closing, contextmanager
from hashlib import sha256
from hmac import digest
import json
import os
from secrets import token_bytes
from pathlib import Path
import sqlite3
import stat

from shipready.independent_readback import OrdinaryRecord, OrdinarySnapshot, new_snapshot_id
from shipready.observation_contract import digest_valid, identifier

_MAX_DB_BYTES=128*1024*1024
_MAX_ROWS=100
_MAX_TAGS=1000


def _value(x):
    # Same identifier alphabet and exact encoding as BrowserJourneyObserver;
    # do not strip stored content to make a wrong identifier look correct.
    if type(x) is not str or not identifier(x):
        raise ValueError("UNSUPPORTED_IDENTIFIER")
    return x


def _check_local(p):
    if not isinstance(p,Path) or not p.is_absolute() or '..' in p.parts or p.anchor.startswith('\\\\'):
        raise ValueError("LOCAL_PATH_REQUIRED")
    # Check every component without following symlinks or NTFS reparse points.
    for entry in (*reversed(p.parents),p):
        st = entry.lstat()
        if stat.S_ISLNK(st.st_mode) or getattr(st,'st_file_attributes',0) & getattr(stat,'FILE_ATTRIBUTE_REPARSE_POINT',0x400):
            raise ValueError("LINK_UNSUPPORTED")


def _authorize(action,arg1,arg2,schema,source):
    # A private helper connection is still constrained to the selected main
    # database. mode=ro alone would allow ATTACH of another writable store.
    if action in (sqlite3.SQLITE_ATTACH,sqlite3.SQLITE_DETACH):
        return sqlite3.SQLITE_DENY
    if action==sqlite3.SQLITE_PRAGMA:
        if (arg1 or "").lower() not in {"table_list","table_xinfo"}:
            return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def _require_table(db,name,fields):
    # SQLite views, virtual/shadow tables and generated/hidden fields must not
    # stand in for independently measured ordinary records. Only constants
    # from snapshot/inventory supply name/fields.
    found=[row for row in db.execute("PRAGMA main.table_list") if row[0]=="main" and row[1]==name]
    if len(found)!=1 or found[0][2]!="table":
        raise ValueError("STORE_TABLE_UNVERIFIED")
    columns={row[1]:row[-1] for row in db.execute("PRAGMA main.table_xinfo("+name+")")}
    if any(columns.get(field)!=0 for field in fields):
        raise ValueError("STORE_COLUMNS_UNVERIFIED")


class DisposableReader:
    """Registered locally once per fresh private guest and approved store."""
    def __init__(self, root: Path, filename: str, project: str, store_digest: str, key: bytes):
        if (not isinstance(root,Path) or type(filename) is not str or
                not filename or filename in (".","..") or any(c in filename for c in "/\\:\x00") or
                not digest_valid(store_digest) or type(key) is not bytes or len(key) != 32):
            raise ValueError("DISPOSABLE_STORE_REQUIRED")
        self._root=root
        self._db = root / filename
        self._project = _value(project)
        self._store = store_digest
        self._key = key
        self._root_identity=self._root_stat()
        self._identity = self._stat()
        # Private per-registration binding for inventory diagnostics. Same
        # key/store/project plus actual identity and one local registration;
        # never export those raw fields or treat the digest as LIVE authority.
        scope_bytes=("|".join((self._store,self._project,str(self._root_identity),str(self._identity)))).encode("ascii")
        self._inventory_scope=digest(self._key, b"inventory-v1\0"+token_bytes(16)+scope_bytes,sha256).hex()
        self._inventory_seq=0

    def _root_stat(self):
        try:
            _check_local(self._root)
            st=self._root.lstat()
            if not stat.S_ISDIR(st.st_mode) or not st.st_ino:
                raise ValueError("DISPOSABLE_DIRECTORY_REQUIRED")
            if os.name=="posix" and (st.st_uid!=os.geteuid() or stat.S_IMODE(st.st_mode)&0o077):
                raise ValueError("DISPOSABLE_DIRECTORY_NOT_PRIVATE")
            return st.st_dev,st.st_ino
        except OSError:
            raise ValueError("DISPOSABLE_DIRECTORY_UNAVAILABLE") from None

    def _stat(self):
        p = self._db
        try:
            if self._root_stat()!=self._root_identity:
                raise ValueError("STORE_DIRECTORY_CHANGED")
            _check_local(p)
            s=p.lstat()
            if not stat.S_ISREG(s.st_mode) or s.st_nlink != 1 or not s.st_ino:
                raise ValueError("STORE_IDENTITY_UNAVAILABLE")
            if not 100<=s.st_size<=_MAX_DB_BYTES:
                raise ValueError("STORE_SIZE_UNSUPPORTED")
            for suffix in ("-wal","-shm","-journal"):
                try:p.with_name(p.name+suffix).lstat()
                except FileNotFoundError:continue
                raise ValueError("STORE_SIDECAR_UNSUPPORTED")
            # Inspect the real SQLite file header BEFORE any SQLite connection.
            # Do not use immutable=1, which can silently miss live changes.
            fd=os.open(p,os.O_RDONLY|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_NONBLOCK",0)|getattr(os,"O_BINARY",0))
            try:
                opened=os.fstat(fd)
                if (opened.st_dev,opened.st_ino)!=(s.st_dev,s.st_ino) or opened.st_nlink!=1 or not stat.S_ISREG(opened.st_mode):
                    raise ValueError("STORE_PATH_CHANGED")
                header=os.read(fd,100)
            finally:os.close(fd)
            if len(header)!=100 or header[:16]!=b"SQLite format 3\x00" or header[18:20]!=b"\x01\x01":
                raise ValueError("STORE_JOURNAL_MODE_UNSUPPORTED")
            return s.st_dev, s.st_ino
        except OSError:
            raise ValueError("DISPOSABLE_STORE_UNAVAILABLE") from None

    @contextmanager
    def _txn(self):
        if self._stat() != self._identity:
            raise ValueError("STORE_CHANGED")
        try:
            with closing(sqlite3.connect(self._db.as_uri()+"?mode=ro", uri=True, timeout=1)) as db:
                db.execute("PRAGMA query_only=ON")
                db.execute("PRAGMA trusted_schema=OFF")
                db.execute("PRAGMA temp_store=MEMORY")
                if hasattr(db,"setlimit"):
                    db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH,1024*1024)
                # Bound pathological scans in an invalid/oversized fixture.
                calls=0
                def progress():
                    nonlocal calls
                    calls+=1
                    return int(calls>5000)
                db.set_progress_handler(progress,1000)
                db.set_authorizer(_authorize)
                db.execute("BEGIN")
                try:
                    if self._stat()!=self._identity:raise ValueError("STORE_CHANGED")
                    yield db
                finally:db.rollback()
        except sqlite3.Error:
            raise ValueError("DISPOSABLE_READ_UNAVAILABLE") from None
        if self._stat() != self._identity:
            raise ValueError("STORE_CHANGED")

    def tag(self, value):
        # Same per-run secret and ID encoding as BrowserJourneyObserver.
        return digest(self._key, _value(value).encode("ascii"), sha256).hex()

    def snapshot(self):
        # Compare all rows of a fresh single-project fixture. Never filter on
        # expected creator, device, returned run ID or case (would mask defects).
        records = []
        seen=set()
        with self._txn() as db:
            _require_table(db,"runs",("id","project_id","creator_id","device_id","case_ids"))
            rows = db.execute("SELECT id,project_id,creator_id,device_id,case_ids "
                              "FROM main.runs ORDER BY id LIMIT 101").fetchall()
            if len(rows)>_MAX_ROWS:
                raise ValueError("READ_LIMIT_EXCEEDED")
            for rid,project,creator,device,raw in rows:
                rid=_value(rid)
                if rid in seen:raise ValueError("DUPLICATE_RECORD_ID")
                seen.add(rid)
                if project != self._project or type(raw) is not str or len(raw)>1024:
                    raise ValueError("STORE_SCOPE_UNVERIFIED")
                try:cases = json.loads(raw)
                except (ValueError,RecursionError):raise ValueError("SINGLE_CASE_REQUIRED") from None
                if type(cases) is not list or len(cases)!=1:
                    raise ValueError("SINGLE_CASE_REQUIRED")
                records.append(OrdinaryRecord(*(self.tag(x) for x in (rid,creator,device,cases[0]))))
            snapshot = OrdinarySnapshot(new_snapshot_id(),self._store,tuple(records))
        return snapshot

    def inventory(self):
        """One transaction, before and after separately controlled registration."""
        with self._txn() as db:
            _require_table(db,"devices",("id","project_id","kind","status"))
            rows = db.execute("SELECT id,project_id,kind,status FROM main.devices LIMIT 101").fetchall()
            if len(rows)>_MAX_ROWS:
                raise ValueError("DEVICE_LIMIT_EXCEEDED")
            seen=set()
            for row in rows:
                rid,project,kind,status=(_value(x) for x in row)
                if rid in seen:raise ValueError("DUPLICATE_DEVICE_ID")
                seen.add(rid)
            virtual = [(rid,status) for rid,p,k,status in rows if p==self._project and k=="virtual"]
            result=dict(total=len(rows),other_projects=sum(p!=self._project for _,p,_,_ in rows),
                        nonvirtual=sum(k!="virtual" for _,_,k,_ in rows),
                        virtual=frozenset(self.tag(i) for i,_ in virtual),
                        online=frozenset(self.tag(i) for i,s in virtual if s=="online"))
        self._inventory_seq+=1
        return {**result,"scope_digest":self._inventory_scope,"sequence":self._inventory_seq}


def _tags(value):
    if not isinstance(value,(list,tuple,set,frozenset)) or len(value)>_MAX_TAGS or not all(digest_valid(t) for t in value):
        raise ValueError("INVENTORY_TAGS_INVALID")
    return set(value),len(value)


def _inventory(value):
    if not isinstance(value,dict) or set(value)!={"total","other_projects","nonvirtual","virtual","online","scope_digest","sequence"}:
        raise ValueError("INVENTORY_INVALID")
    total,other,nonvirtual=(value[k] for k in ("total","other_projects","nonvirtual"))
    virtual,n=_tags(value["virtual"]);online,m=_tags(value["online"])
    if (not digest_valid(value["scope_digest"]) or type(value["sequence"]) is not int or value["sequence"]<1
            or any(type(v) is not int or not 0<=v<=_MAX_ROWS for v in (total,other,nonvirtual))
            or n!=len(virtual) or m!=len(online) or not online<=virtual
            or other+len(virtual)>total or nonvirtual+len(virtual)>total):
        raise ValueError("INVENTORY_INVALID")
    return virtual,online


def inventory_diff(before, after, created_tags, visible_tags):
    """Counts only. Diagnostic, never a replacement for the frozen preflight."""
    old,_=_inventory(before)
    new,online=_inventory(after)
    if before["scope_digest"]!=after["scope_digest"] or before["sequence"]>=after["sequence"]:
        raise ValueError("INVENTORY_SCOPE_OR_ORDER_UNVERIFIED")
    created,n=_tags(created_tags);visible,m=_tags(visible_tags)
    return dict(total_before=before["total"],total_after=after["total"],
                other_projects=after["other_projects"],nonvirtual=after["nonvirtual"],
                in_scope=len(new),online=len(online),added=len(new-old),removed=len(old-new),
                returned_missing=len(created-new),unexpected_new=len(new-old-created),
                returned_existing=len(created&old),not_visible=len(new-visible),
                visible_outside_scope=len(visible-new),visible_online=len(visible&online),
                duplicate_returned=n-len(created),duplicate_visible=m-len(visible))
