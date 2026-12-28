"""One bounded PDF subprocess. Input bytes only, never a URL or filename."""
import io
import json
import os
import sys

MAX_BYTES=1024*1024

def limits():
    if os.name!='nt':
        import resource
        resource.setrlimit(resource.RLIMIT_AS,(512*1024*1024,512*1024*1024))
        resource.setrlimit(resource.RLIMIT_CPU,(8,8))
        return True
    # Windows job memory cap; fail closed when process assignment is not permitted.
    import ctypes
    from ctypes import wintypes
    class Basic(ctypes.Structure):
        _fields_=[('PerProcessUserTimeLimit',ctypes.c_int64),('PerJobUserTimeLimit',ctypes.c_int64),('LimitFlags',wintypes.DWORD),('MinimumWorkingSetSize',ctypes.c_size_t),('MaximumWorkingSetSize',ctypes.c_size_t),('ActiveProcessLimit',wintypes.DWORD),('Affinity',ctypes.c_size_t),('PriorityClass',wintypes.DWORD),('SchedulingClass',wintypes.DWORD)]
    class IO(ctypes.Structure):
        _fields_=[(k,ctypes.c_uint64) for k in ('ReadOperationCount','WriteOperationCount','OtherOperationCount','ReadTransferCount','WriteTransferCount','OtherTransferCount')]
    class Extended(ctypes.Structure):
        _fields_=[('BasicLimitInformation',Basic),('IoInfo',IO),('ProcessMemoryLimit',ctypes.c_size_t),('JobMemoryLimit',ctypes.c_size_t),('PeakProcessMemoryUsed',ctypes.c_size_t),('PeakJobMemoryUsed',ctypes.c_size_t)]
    k=ctypes.WinDLL('kernel32',use_last_error=True)
    k.CreateJobObjectW.restype=wintypes.HANDLE;k.CreateJobObjectW.argtypes=[ctypes.c_void_p,wintypes.LPCWSTR]
    k.GetCurrentProcess.restype=wintypes.HANDLE
    k.SetInformationJobObject.argtypes=[wintypes.HANDLE,ctypes.c_int,ctypes.c_void_p,wintypes.DWORD]
    k.AssignProcessToJobObject.argtypes=[wintypes.HANDLE,wintypes.HANDLE]
    handle=k.CreateJobObjectW(None,None);settings=Extended();settings.BasicLimitInformation.LimitFlags=0x100;settings.ProcessMemoryLimit=512*1024*1024
    return bool(handle and k.SetInformationJobObject(handle,9,ctypes.byref(settings),ctypes.sizeof(settings)) and k.AssignProcessToJobObject(handle,k.GetCurrentProcess()))

def main():
    try:
        if not limits():return {'error':'PDF_RESOURCE_LIMIT_UNAVAILABLE'}
    except Exception:return {'error':'PDF_RESOURCE_LIMIT_UNAVAILABLE'}
    try:from pypdf import PdfReader
    except ImportError:return {'error':'PDF_DEPENDENCY_MISSING'}
    try:
        data=sys.stdin.buffer.read(MAX_BYTES+1)
        if not data.startswith(b'%PDF-') or len(data)>MAX_BYTES:return {'error':'INVALID'}
        reader=PdfReader(io.BytesIO(data),strict=True)
        if reader.is_encrypted or not 1<=len(reader.pages)<=50:return {'error':'INVALID'}
        # No interpretation of JavaScript, links, form actions or attachments.
        pages=[];total=0
        for page in reader.pages:
            text=page.extract_text() or '';total+=len(text)
            if total>100_000:return {'error':'INVALID'}
            pages.append(text)
        return {'pages':pages}
    except Exception:return {'error':'INVALID'}

if __name__=='__main__':
    sys.stdout.write(json.dumps(main(),ensure_ascii=True,separators=(',',':')))
