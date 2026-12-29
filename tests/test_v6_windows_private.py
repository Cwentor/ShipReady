"""Windows actual ACL, reparse and handle controls; no cross-account login."""
from pathlib import Path
import os, subprocess, asyncio
import pytest
from shipready.v6_owner_driver import SyntheticOwnerTaskDriver, DriverRefused, create_private_synthetic_directory
from shipready import v6_windows_private as private
from test_v6_owner_registration import Drill


def test_exact_acl_rejects_foreign_owner_admin_other_inherited_and_unprotected():
    sid="S-1-5-21-10-20-30-1001";system="S-1-5-18";foreign="S-1-5-21-10-20-30-1002";admin="S-1-5-32-544"
    aces=[(0,3,0x1f01ff,sid),(0,3,0x1f01ff,system)]
    assert private.acl_entries_allowed(sid,sid,True,aces,directory=True)
    for owner,protected,entries in [(foreign,True,aces),(sid,False,aces),(sid,True,aces+[(0,3,0x1f01ff,admin)]),
             (sid,True,[(0,3,0x1f01ff,sid),(0,3,0x1f01ff,foreign)]),(sid,True,[(0,19,0x1f01ff,sid)]),
             (sid,True,[(0,3,0x1f01ff,system)]),(sid,True,[(0,3,0x1f01ff,sid),(0,3,0x1f01ff,sid)])]:
        assert not private.acl_entries_allowed(owner,sid,protected,entries,directory=True)


@pytest.mark.skipif(os.name!="nt",reason="real Windows ACL and handle probe")
def test_actual_private_directory_and_evidence_handles(tmp_path):
    root=create_private_synthetic_directory(tmp_path/"private")
    initial=private.private_info(root,directory=True).identity
    data=root/"fixture.bin";written=private.write_exclusive(data,b"synthetic")
    raw,observed=private.read_bounded(data,100)
    assert raw==b"synthetic" and observed.identity==written.identity and observed.links==1
    with pytest.raises(private.WindowsPrivateError):private.write_exclusive(data,b"should never overwrite")
    assert private.read_bounded(data,100)[0]==b"synthetic"
    inherited=root/"inherited.bin";inherited.write_bytes(b"synthetic")
    with pytest.raises(private.WindowsPrivateError):private.read_bounded(inherited,100)
    # Own hardlink only; refuse reading even with the expected protected ACL.
    link=root/"hardlinked.bin";os.link(data,link)
    try:
        with pytest.raises(private.WindowsPrivateError):private.read_bounded(data,100)
    finally:link.unlink()
    assert private.read_bounded(data,100)[0]==b"synthetic"
    moved=tmp_path/"moved"
    with private.hold_private_file(data):
        try:root.rename(moved)
        except OSError:pass
        else:
            moved.rename(root)
            pytest.fail("guarded ancestor renamed while handle held")
    assert private.private_info(root,directory=True).identity==initial


@pytest.mark.skipif(os.name!="nt",reason="real Windows ACL and junction probe")
def test_actual_inherited_and_junction_targets_rejected_before_lab_start(tmp_path):
    d=Drill(task_kind="SAME_ID_DELAYED_RESPONSE")
    browser=os.environ.get("SHIPREADY_CHROMIUM_EXECUTABLE")
    if not browser:pytest.skip("explicit pinned browser path required")
    ordinary=tmp_path/"ordinary";ordinary.mkdir()
    with pytest.raises(DriverRefused,match="V6_PRIVATE_DIRECTORY_ACL_UNVERIFIED"):
        SyntheticOwnerTaskDriver(ordinary,expected_scope=d.scope,expected_aliases=d.common,chromium_executable=Path(browser))
    assert not (ordinary/"detail.sqlite3").exists()
    protected=create_private_synthetic_directory(tmp_path/"protected")
    junction=tmp_path/"junction"
    # No symlink privilege or ACL change; this is a junction in the disposable
    # test root only. Remove the verified junction itself (not its target).
    result=subprocess.run([os.environ.get("ComSpec",r"C:\Windows\System32\cmd.exe"),"/d","/c","mklink","/J",str(junction),str(protected)],
                          stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=10)
    assert result.returncode==0 and os.path.isjunction(junction),"real disposable directory junction unavailable"
    try:
        with pytest.raises(DriverRefused,match="V6_PRIVATE_DIRECTORY_ACL_UNVERIFIED"):
            SyntheticOwnerTaskDriver(junction,expected_scope=d.scope,expected_aliases=d.common,chromium_executable=Path(browser))
        assert not (protected/"detail.sqlite3").exists()
    finally:
        assert os.path.isjunction(junction)
        junction.rmdir()
    assert protected.is_dir()


@pytest.mark.skipif(os.name!="nt",reason="actual Windows stored identity exchange control")
def test_actual_remembered_parent_and_file_identity_reject_exchange_before_io(tmp_path,monkeypatch):
    from shipready.v6_owner_driver import _Vault
    original=create_private_synthetic_directory(tmp_path/"original")
    replacement=create_private_synthetic_directory(tmp_path/"replacement")
    moved=tmp_path/"moved"
    vault=_Vault(original)
    before=vault.identity
    old_write=private.write_exclusive
    exchanged=False
    def exchange_before_helper(path,raw,**kwargs):
        nonlocal exchanged
        original.rename(moved);replacement.rename(original);exchanged=True
        return old_write(path,raw,**kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(private,"write_exclusive",exchange_before_helper)
        with pytest.raises(private.WindowsPrivateError):vault._write("must-not-exist.bin",b"synthetic")
    assert exchanged and not (original/"must-not-exist.bin").exists() and not (moved/"must-not-exist.bin").exists()
    assert private.private_info(original,directory=True).identity!=before
    evidence=original/"evidence.bin";private.write_exclusive(evidence,b"synthetic")
    with pytest.raises(private.WindowsPrivateError):private.read_bounded(evidence,100,expected_parent_identity=before)
    # The foreign root remains untouched by a stale expected identity. Return
    # both disposable directories to their initial names before cleanup.
    original.rename(replacement);moved.rename(original)
    assert private.private_info(original,directory=True).identity==before
    db=original/"fixture.sqlite3"
    first=private.write_exclusive(db,b"synthetic",expected_parent_identity=before).identity
    db.rename(original/"prior.sqlite3")
    private.write_exclusive(db,b"synthetic",expected_parent_identity=before)
    reached=False
    with pytest.raises(private.WindowsPrivateError):
        with private.hold_private_file(db,expected_parent_identity=before,expected_file_identity=first):
            reached=True
    assert reached is False
    with pytest.raises(private.WindowsPrivateError):private.read_bounded(db,100,expected_parent_identity=before,expected_file_identity=first)


@pytest.mark.skipif(os.name!="nt",reason="actual Windows startup identity exchange control")
def test_actual_constructor_root_exchange_rejected_before_fixture_database(tmp_path,monkeypatch):
    from shipready import v6_owner_driver as module
    browser=os.environ.get("SHIPREADY_CHROMIUM_EXECUTABLE")
    if not browser:pytest.skip("explicit pinned browser path required")
    selected=create_private_synthetic_directory(tmp_path/"selected")
    alternate=create_private_synthetic_directory(tmp_path/"alternate")
    moved=tmp_path/"moved"
    remembered=private.private_info(selected,directory=True).identity
    d=Drill(task_kind="SAME_ID_DELAYED_RESPONSE")
    original=module._Lab.__init__
    def exchange(owner_lab,path,variant,**kwargs):
        selected.rename(moved);alternate.rename(selected)
        return original(owner_lab,path,variant,**kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(module._Lab,"__init__",exchange)
        with pytest.raises(DriverRefused,match="V6_READBACK_DIRECTORY_CHANGED"):
            SyntheticOwnerTaskDriver(selected,expected_scope=d.scope,expected_aliases=d.common,chromium_executable=Path(browser))
    assert not (selected/"detail.sqlite3").exists() and not (moved/"detail.sqlite3").exists()
    selected.rename(alternate);moved.rename(selected)
    assert private.private_info(selected,directory=True).identity==remembered
