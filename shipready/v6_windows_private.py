"""Native Windows private storage guard for the finite V6 synthetic lab.

Use the existing protected owner/SYSTEM-only descriptor policy, then
independently check actual open handles (not SDDL claims from a caller).
Only the process user and local SYSTEM ACEs are allowed, no administrators,
other accounts, inherited or unprotected ACLs. Privileged administrators or
SYSTEM taking ownership are outside an ordinary user's ACL threat model.
Do not modify existing directories or grant access to any new principal.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path

class WindowsPrivateError(OSError):
    pass


def _require(ok):
    if not ok:
        raise WindowsPrivateError("Windows owner-only private storage could not be verified")


def _apis():
    _require(os.name == "nt")
    try:
        import win32api, win32file, win32security, win32con, ntsecuritycon, pywintypes
        return win32api, win32file, win32security, win32con, ntsecuritycon, pywintypes
    except ImportError:
        raise WindowsPrivateError("Native Windows security APIs unavailable") from None


def _current_sid(api,security,con,pytypes):
    # Filesystem access under an impersonated thread is not the process owner
    # identity. Refuse even same-user impersonation rather than infer it.
    try:
        thread_token=security.OpenThreadToken(api.GetCurrentThread(),con.TOKEN_QUERY,True)
    except pytypes.error as exc:
        _require(exc.winerror == 1008)  # ERROR_NO_TOKEN
    else:
        thread_token.Close()
        raise WindowsPrivateError("Impersonated Windows thread is not qualified")
    token=security.OpenProcessToken(api.GetCurrentProcess(),con.TOKEN_QUERY)
    try:
        sid=security.ConvertSidToStringSid(security.GetTokenInformation(token,security.TokenUser)[0])
        _require(isinstance(sid,str) and sid.startswith("S-1-") and sid not in
                 {"S-1-5-18","S-1-5-19","S-1-5-20","S-1-5-7"})
        return sid
    finally:token.Close()


def acl_entries_allowed(owner, current_sid, protected, aces, *, directory):
    """Exact allowlist evaluated against actual native descriptor fields."""
    if owner != current_sid or not protected or not isinstance(aces,list) or not 1<=len(aces)<=2:
        return False
    admitted=set()
    for kind,flags,mask,sid in aces:
        if (kind != 0 or flags != (3 if directory else 0) or mask != 0x1f01ff
                or sid not in (current_sid,"S-1-5-18") or sid in admitted):
            return False
        admitted.add(sid)
    return current_sid in admitted


@dataclass(frozen=True)
class _Info:
    volume: int
    index: int
    size: int
    links: int
    created: object
    modified: object

    @property
    def identity(self):return self.volume,self.index


def _inspect_handle(handle, *, directory):
    api,files,security,con,rights,pytypes=_apis()
    try:
        sid=_current_sid(api,security,con,pytypes)
        sd=security.GetSecurityInfo(handle,security.SE_FILE_OBJECT,
            security.OWNER_SECURITY_INFORMATION|security.DACL_SECURITY_INFORMATION)
        owner=security.ConvertSidToStringSid(sd.GetSecurityDescriptorOwner())
        control,_=sd.GetSecurityDescriptorControl()
        dacl=sd.GetSecurityDescriptorDacl()
        _require(dacl is not None and 1<=dacl.GetAceCount()<=2)
        aces=[]
        for i in range(dacl.GetAceCount()):
            item=dacl.GetAce(i)
            _require(len(item)==3 and len(item[0])==2)
            (kind,flags),mask,principal=item
            aces.append((kind,flags,mask,security.ConvertSidToStringSid(principal)))
        _require(acl_entries_allowed(owner,sid,bool(control & security.SE_DACL_PROTECTED),aces,directory=directory))
        attrs,created,_access,modified,volume,high,low,links,hi,lo=files.GetFileInformationByHandle(handle)
        _require(not attrs & 0x400 and bool(attrs & 0x10)==directory)  # reparse, directory
        index=(hi<<32)|lo;size=(high<<32)|low
        _require(type(volume) is int and volume != 0 and index != 0 and (directory or links==1))
        return _Info(volume,index,size,links,created,modified)
    except WindowsPrivateError:raise
    except (OSError,ValueError,TypeError,AttributeError,pytypes.error):
        raise WindowsPrivateError("Native Windows private handle inspection failed") from None


@contextmanager
def _pinned_parents(path: Path):
    """Hold each fixed-volume ancestor without WRITE/DELETE sharing."""
    _require(isinstance(path,Path) and path.is_absolute() and ".." not in path.parts)
    from scripts import windows_private_acl as acl
    try:acl._path(path,new=True)  # fixed local drive, no ancestor reparse
    except (OSError,ValueError):raise WindowsPrivateError("Unverified Windows private ancestors") from None
    _,files,_,con,_,pytypes=_apis()
    handles=[]
    def ident(handle):
        attrs,_c,_a,_m,volume,_h,_l,_n,hi,lo=files.GetFileInformationByHandle(handle)
        index=(hi<<32)|lo
        _require(not attrs&0x400 and attrs&0x10 and volume!=0 and index!=0)
        return volume,index
    try:
        volume=None
        identities=[]
        for part in reversed(path.parents):
            handle=files.CreateFile(str(part),0x80,con.FILE_SHARE_READ,None,con.OPEN_EXISTING,
                                    0x00200000|con.FILE_FLAG_BACKUP_SEMANTICS,None)
            handles.append(handle)
            v,i=ident(handle)
            _require(volume is None or v==volume);volume=v
            identities.append((v,i))
        yield
        _require([ident(h) for h in handles]==identities)
        acl._path(path,new=True)
    except WindowsPrivateError:raise
    except (OSError,ValueError,pytypes.error):raise WindowsPrivateError("Could not retain guarded Windows ancestors") from None
    finally:
        for handle in reversed(handles):handle.Close()


def _descriptor(directory):
    api,_,security,con,_,pytypes=_apis()
    sid=_current_sid(api,security,con,pytypes)
    flags="OICI" if directory else ""
    sddl=f"O:{sid}D:P(A;{flags};FA;;;{sid})(A;{flags};FA;;;SY)"
    sa=pytypes.SECURITY_ATTRIBUTES()
    sa.SECURITY_DESCRIPTOR=security.ConvertStringSecurityDescriptorToSecurityDescriptor(sddl,1)
    sa.bInheritHandle=False
    return sa


def _open(path:Path,*,directory,read=False):
    _require(isinstance(path,Path) and path.is_absolute())
    from scripts import windows_private_acl as acl
    # Existing helper verifies fixed local drive, all ancestors not reparse,
    # exact actual owner and protected DACL; handle inspection independently
    # checks identity and attributes without following a final reparse point.
    try:acl.verify_private(path,directory=directory)
    except (OSError,ValueError):raise WindowsPrivateError("Unverified Windows private path") from None
    _,files,_,con,_,pytypes=_apis()
    try:
        handle=files.CreateFile(str(path),con.GENERIC_READ if read else con.READ_CONTROL|0x80,
            con.FILE_SHARE_READ if read else con.FILE_SHARE_READ|con.FILE_SHARE_WRITE,
            None,con.OPEN_EXISTING,0x00200000|con.FILE_FLAG_BACKUP_SEMANTICS,None)
        return handle
    except (OSError,pytypes.error):raise WindowsPrivateError("Cannot open guarded Windows private path") from None


def private_info(path,*,directory):
    with _pinned_parents(path):
        handle=_open(path,directory=directory)
        try:return _inspect_handle(handle,directory=directory)
        finally:handle.Close()


def create_directory(path):
    """Only exclusive creation of a new private directory, not ACL repair."""
    _require(isinstance(path,Path) and path.is_absolute() and not os.path.lexists(path))
    _,files,_,_,_,pytypes=_apis()
    with _pinned_parents(path):
        try:files.CreateDirectory(str(path),_descriptor(True))
        except (OSError,ValueError,pytypes.error):raise WindowsPrivateError("Cannot exclusively create private Windows directory") from None
        # Never delete by a newly resolved name after failure. No evidence is
        # written, and a refused fresh directory remains for local inspection.
        private_info(path,directory=True)
    return path


def write_exclusive(path,raw,*,expected_parent_identity=None):
    """Atomically create protected ACL, verify same new write handle first."""
    _require(isinstance(path,Path) and path.is_absolute() and type(raw) is bytes)
    _,files,_,con,_,pytypes=_apis()
    with _pinned_parents(path):
        parent=private_info(path.parent,directory=True).identity
        _require(expected_parent_identity is None or parent==expected_parent_identity)
        try:
            handle=files.CreateFile(str(path),con.GENERIC_WRITE|con.READ_CONTROL,con.FILE_SHARE_READ,
                _descriptor(False),con.CREATE_NEW,0x00200000|0x80,None)
        except (OSError,ValueError,pytypes.error):raise WindowsPrivateError("Cannot exclusively create private Windows file") from None
        try:
            initial=_inspect_handle(handle,directory=False);_require(initial.size==0)
            if raw:
                status,n=files.WriteFile(handle,raw)
                _require(status==0 and n==len(raw))
            files.FlushFileBuffers(handle)
            final=_inspect_handle(handle,directory=False)
            _require(final.identity==initial.identity and final.size==len(raw))
        except (OSError,ValueError,pytypes.error):raise WindowsPrivateError("Private Windows write failed") from None
        finally:handle.Close()
        after=private_info(path,directory=False)
        _require(after.identity==initial.identity and after.size==len(raw)
                 and private_info(path.parent,directory=True).identity==parent)
        return after


def read_bounded(path,bound,*,minimum=1,expected_parent_identity=None,expected_file_identity=None):
    """Recheck protected path and same identity/bytes while reading a handle."""
    _require(type(bound) is int and type(minimum) is int and 0<minimum<=bound<=8*1024*1024)
    _,files,_,_,_,pytypes=_apis()
    with _pinned_parents(path):
        parent=private_info(path.parent,directory=True).identity
        _require(expected_parent_identity is None or parent==expected_parent_identity)
        before=private_info(path,directory=False)
        _require(expected_file_identity is None or before.identity==expected_file_identity)
        _require(minimum<=before.size<=bound)
        handle=_open(path,directory=False,read=True)
        try:
            first=_inspect_handle(handle,directory=False);_require(first==before)
            try:status,raw=files.ReadFile(handle,bound+1)
            except (OSError,pytypes.error):raise WindowsPrivateError("Guarded Windows file read failed") from None
            last=_inspect_handle(handle,directory=False)
            _require(status==0 and type(raw) is bytes and len(raw)==first.size and first==last)
        finally:handle.Close()
        after=private_info(path,directory=False)
        _require(after==before and private_info(path.parent,directory=True).identity==parent)
        return raw,before


@contextmanager
def hold_private_file(path,*,writable=False,expected_parent_identity=None,expected_file_identity=None):
    """Hold guarded path/file identity for an external SQLite connection.

    Read-only holds deny write/delete sharing; initialization holds permit
    write sharing of this one newly-created file but never delete/rename.
    Only the disposable fixture uses writable=True.
    """
    with _pinned_parents(path):
        parent=private_info(path.parent,directory=True).identity
        _require(expected_parent_identity is None or parent==expected_parent_identity)
        handle=_open(path,directory=False,read=not writable)
        try:
            before=_inspect_handle(handle,directory=False)
            _require(expected_file_identity is None or before.identity==expected_file_identity)
            yield before
            after=_inspect_handle(handle,directory=False)
            _require(after.identity==before.identity and (writable or before==after))
            _require(private_info(path,directory=False).identity==before.identity
                     and private_info(path.parent,directory=True).identity==parent)
        finally:handle.Close()
