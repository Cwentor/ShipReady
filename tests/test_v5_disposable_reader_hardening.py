"""Independent negative controls for QA-only disposable SQLite readback.

All databases/symlinks and attach targets are freshly created within a
temporary test directory; no actual application or owner data is involved.
"""
from __future__ import annotations

from contextlib import closing
import os
import secrets
import sqlite3
import tempfile
import unittest
from pathlib import Path

from qa.owner_target.autotest_sqlite_probe import DisposableReader, inventory_diff


class IndependentProbe(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name).resolve()
        self.path=self.root/"probe.sqlite"
        self.key=secrets.token_bytes(32)
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
              CREATE TABLE runs(id TEXT PRIMARY KEY,project_id TEXT,creator_id TEXT,device_id TEXT,case_ids TEXT);
              CREATE TABLE devices(id TEXT PRIMARY KEY,project_id TEXT,kind TEXT,status TEXT);
              INSERT INTO devices VALUES ('seed','P','virtual','online');
            """)
        self.reader=DisposableReader(self.root,self.path.name,"P","a"*64,self.key)

    def write(self,sql):
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(sql)

    def test_authorized_read_does_not_change_bytes_or_sidecars(self):
        self.write("""INSERT INTO runs VALUES ('r','P','actor','d','["c"]');""")
        before={p.name:p.read_bytes() for p in self.root.iterdir()}
        first=self.reader.snapshot();second=self.reader.snapshot()
        self.assertNotEqual(first.snapshot_id,second.snapshot_id)
        self.assertEqual(first.records,second.records)
        self.assertEqual({p.name:p.read_bytes() for p in self.root.iterdir()},before)

    def test_view_cannot_masquerade_as_runs(self):
        self.write("""DROP TABLE runs;
          CREATE VIEW runs AS SELECT 'fake' AS id,'P' AS project_id,'actor' AS creator_id,'d' AS device_id,'["c"]' AS case_ids;""")
        with self.assertRaises(ValueError):self.reader.snapshot()

    def test_device_view_cannot_masquerade_as_physical_inventory(self):
        self.write("""DROP TABLE devices;
          CREATE VIEW devices AS SELECT 'fake' AS id,'P' AS project_id,'virtual' AS kind,'online' AS status;""")
        with self.assertRaises(ValueError):self.reader.inventory()

    def test_duplicate_device_identity_is_not_deduplicated_to_clean_inventory(self):
        self.write("""DROP TABLE devices;CREATE TABLE devices(id TEXT, project_id TEXT, kind TEXT, status TEXT);
          INSERT INTO devices VALUES ('dup','P','virtual','online'),('dup','P','virtual','offline');""")
        with self.assertRaises(ValueError):self.reader.inventory()

    def test_duplicate_record_identity_rejected_at_probe(self):
        self.write("""DROP TABLE runs;CREATE TABLE runs(id TEXT,project_id TEXT,creator_id TEXT,device_id TEXT,case_ids TEXT);
          INSERT INTO runs VALUES ('dup','P','actor','d','["a"]'),('dup','P','actor','d','["b"]');""")
        with self.assertRaises(ValueError):self.reader.snapshot()

    def test_linked_sidecar_refused_before_sqlite_open(self):
        external=self.root/"sentinel";external.write_bytes(b"untouched")
        sidecar=self.root/(self.path.name+"-wal")
        try:sidecar.symlink_to(external)
        except (OSError,NotImplementedError) as e:
            self.skipTest(f"host does not permit actual symlink: {type(e).__name__}")
        with self.assertRaises(ValueError):self.reader.snapshot()
        self.assertEqual(external.read_bytes(),b"untouched")

    def test_wal_header_no_sidecar_creation_or_shm_write(self):
        with closing(sqlite3.connect(self.path)) as db:
            mode=db.execute("PRAGMA journal_mode=WAL").fetchone()[0]
            self.assertEqual(mode,"wal")
        self.assertEqual(self.path.read_bytes()[18:20],b"\x02\x02")
        before={p.name:p.read_bytes() for p in self.root.iterdir()}
        with self.assertRaises(ValueError):self.reader.snapshot()
        self.assertEqual({p.name:p.read_bytes() for p in self.root.iterdir()},before)

    def test_read_connection_cannot_attach_other_writable_db(self):
        outside=self.root/"unapproved.sqlite"
        with self.reader._txn() as db:
            with self.assertRaises(sqlite3.DatabaseError):
                db.execute("ATTACH DATABASE ? AS outside",(str(outside),))
        self.assertFalse(outside.exists())

    def test_rollback_journal_sidecar_rejected_untouched(self):
        sidecar=self.root/(self.path.name+"-journal")
        sidecar.write_bytes(b"synthetic incomplete journal")
        before=sidecar.read_bytes()
        with self.assertRaises(ValueError):self.reader.inventory()
        self.assertEqual(sidecar.read_bytes(),before)

    def test_database_replacement_and_hardlink_rejected(self):
        original=self.root/"prior.sqlite"
        self.path.rename(original)
        with closing(sqlite3.connect(self.path)) as db:db.execute("CREATE TABLE runs(id TEXT)")
        with self.assertRaises(ValueError):self.reader.snapshot()
        self.path.unlink();original.rename(self.path)
        alias=self.root/"alias.sqlite"
        try:alias.hardlink_to(self.path)
        except (OSError,NotImplementedError) as e:self.skipTest(f"hardlink unavailable: {type(e).__name__}")
        with self.assertRaises(ValueError):self.reader.snapshot()

    def test_inventory_diff_retains_duplicate_registration_count(self):
        before=self.reader.inventory()
        self.write("INSERT INTO devices VALUES ('v2','P','virtual','online');")
        tag=self.reader.tag("v2")
        d=inventory_diff(before,self.reader.inventory(),[tag,tag],[self.reader.tag("seed"),tag,tag])
        self.assertEqual(d["duplicate_returned"],1)
        self.assertEqual(d["duplicate_visible"],1)
        self.assertEqual(d["added"],1)

    def test_resolved_wrong_identity_not_filtered_or_normalized(self):
        self.write("""INSERT INTO runs VALUES ('r-other','P','unexpected-actor','unexpected-device','["unexpected-case"]');""")
        record,=self.reader.snapshot().records
        self.assertEqual(record.record_id_digest,self.reader.tag("r-other"))
        self.assertEqual(record.creator_digest,self.reader.tag("unexpected-actor"))
        self.assertEqual(record.device_digest,self.reader.tag("unexpected-device"))
        self.assertEqual(record.case_digest,self.reader.tag("unexpected-case"))
        with self.assertRaises(ValueError):self.reader.tag("bad\nidentifier")

    def test_inventory_refuses_cross_registration_and_reversed_order(self):
        before=self.reader.inventory();after=self.reader.inventory()
        other=DisposableReader(self.root,self.path.name,"P","a"*64,secrets.token_bytes(32)).inventory()
        with self.assertRaises(ValueError):inventory_diff(before,other,[],[])
        with self.assertRaises(ValueError):inventory_diff(after,before,[],[])
        with self.assertRaises(ValueError):inventory_diff(before,before,[],[])
        self.assertEqual(inventory_diff(before,after,[],[])["total_after"],1)

    def test_inventory_rejects_forged_online_count(self):
        before=self.reader.inventory();after=self.reader.inventory()
        with self.assertRaises(ValueError):
            inventory_diff(before,{**after,"online":frozenset([self.reader.tag("unrelated")])},[],[])
        with self.assertRaises(ValueError):
            inventory_diff(before,after,["not-a-digest"],[])

    def test_query_only_pragma_cannot_be_disabled(self):
        with self.reader._txn() as db:
            with self.assertRaises(sqlite3.DatabaseError):db.execute("PRAGMA query_only=OFF")
            with self.assertRaises(sqlite3.DatabaseError):db.execute("CREATE TEMP TABLE unapproved(id)")


    def test_bounded_records_and_devices_without_filtering(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.executemany("INSERT INTO runs VALUES (?,?,?,?,?)",[
                (f"r{i}","P","actor","device",'["case"]') for i in range(101)])
            db.executemany("INSERT INTO devices VALUES (?,?,?,?)",[
                (f"d{i}","P","virtual","online") for i in range(100)])
            db.commit()
        with self.assertRaises(ValueError):self.reader.snapshot()
        with self.assertRaises(ValueError):self.reader.inventory()

    def test_generated_identifier_column_rejected(self):
        self.write("""DROP TABLE runs;
          CREATE TABLE runs(id TEXT PRIMARY KEY,project_id TEXT,
              creator_id TEXT GENERATED ALWAYS AS ('fabricated') STORED,device_id TEXT,case_ids TEXT);
          INSERT INTO runs(id,project_id,device_id,case_ids) VALUES ('r','P','d','["c"]');""")
        with self.assertRaises(ValueError):self.reader.snapshot()

    @unittest.skipUnless(os.name=="posix","POSIX owner/mode check only; Windows ACL separately qualified")
    def test_directory_permission_change_rejected(self):
        self.root.chmod(0o755)
        try:
            with self.assertRaises(ValueError):self.reader.snapshot()
            with self.assertRaises(ValueError):
                DisposableReader(self.root,self.path.name,"P","a"*64,self.key)
        finally:self.root.chmod(0o700)
