import secrets
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from qa.owner_target.autotest_sqlite_probe import DisposableReader, inventory_diff
from shipready.independent_readback import OrdinaryReadbackSession


class ProbeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.file = self.root / 'test.db'
        self.db = sqlite3.connect(self.file)
        self.addCleanup(self.db.close)
        self.db.executescript("""
        CREATE TABLE runs(id TEXT PRIMARY KEY, project_id TEXT, creator_id TEXT, device_id TEXT, case_ids TEXT);
        CREATE TABLE devices(id TEXT PRIMARY KEY, project_id TEXT, kind TEXT, status TEXT);
        INSERT INTO devices VALUES ('seed','P','virtual','online');
        """)
        self.reader = DisposableReader(self.root, 'test.db', 'P', 'a'*64, secrets.token_bytes(32))

    def add(self, project="P", cases='["case"]'):
        self.db.execute("INSERT INTO runs VALUES ('r',?,'actor','device',?)",(project,cases))
        self.db.commit()

    def test_session(self):
        evidence = self.root / 'proof'
        evidence.mkdir(mode=0o700)
        scope = dict(project_id="P", revision="rev1", run_id="run1", case_id="case1",
                     case_version=1, plan_digest="b"*64,rule_digest="c"*64,target_build="d"*64)
        session = OrdinaryReadbackSession(evidence,scope=scope,store_digest="a"*64,
                  reader_ref="reader1",reader=self.reader.snapshot,authorized=True,
                  deadline_ns=time.monotonic_ns()+10**10,allowed_delay_ms=0)
        first = session.capture("before")
        self.assertEqual(session.verify(first,scope=scope,stage="before")["records"],[])
        self.add()
        ids=set()
        for i,stage in enumerate(("after","refreshed","relogin")):
            anchor=dict(evidence_id="fake_ref_"+str(i),evidence_digest=str(i)*64)
            if not i:
                session.note_create_response(anchor)
            ref=session.capture(stage,causal_ref=anchor)
            data=session.verify(ref,scope=scope,stage=stage,causal_ref=anchor)
            self.assertEqual(data["records"][0]["record_id_digest"], self.reader.tag("r"))
            self.assertIsNone(session.verify(ref,scope={**scope,"run_id":"wrong"},stage=stage,causal_ref=anchor))
            ids.add(data["snapshot_id"])
        self.assertEqual(len(ids),3)

    def test_monitor(self):
        before=self.reader.inventory()
        self.db.executemany("INSERT INTO devices VALUES (?,?,?,?)",[
            ("v2","P","virtual","online"),("v3","P","virtual","offline"),("v4","Q","virtual","online")])
        self.db.commit()
        t=self.reader.tag
        d=inventory_diff(before,self.reader.inventory(),[t("v2"),t("v3")],[t("seed"),t("v2")])
        self.assertEqual([d[k] for k in ["total_after","in_scope","added","visible_online","other_projects","not_visible"]],[4,3,2,2,1,1])

    def test_wrong_project(self):
        self.add("other")
        with self.assertRaises(ValueError):self.reader.snapshot()

    def test_multiple(self):
        self.add(cases='["a","b"]')
        with self.assertRaises(ValueError):self.reader.snapshot()

    def test_no_directory_escape(self):
        with self.assertRaises(ValueError):
            DisposableReader(self.root, '../test.db','P','a'*64,secrets.token_bytes(32))

    def test_read_only(self):
        with self.reader._txn() as db:
            with self.assertRaises(sqlite3.OperationalError):
                db.execute("DELETE FROM devices")
