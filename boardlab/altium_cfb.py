"""Resize existing Altium compound-file streams on a fresh copy using Windows structured storage."""
from contextlib import contextmanager, ExitStack
import ctypes
import hashlib
import os
from pathlib import Path
import shutil
import tempfile

from altium_ole import open_ole


def _digest(file):
    sha = hashlib.sha256()
    for block in iter(lambda:file.read(1024*1024),b""):
        sha.update(block)
    return sha.hexdigest()


def _file_hash(path):
    with path.open("rb") as f:
        return _digest(f)


def _inventory(path):
    with open_ole(path) as document:
        streams = {}
        for parts in document.listdir():
            with document.openstream(parts) as stream:
                streams[tuple(parts)] = (document.get_size(parts),_digest(stream))
        # Explicitly retain empty storage entries and application class IDs as well as stream payloads.
        containers = {tuple(parts):document.getclsid(parts)
                      for parts in document.listdir(streams=False,storages=True)}
        containers[()] = document.root.clsid
    return streams,containers


def _check(result,operation):
    if result < 0:
        raise OSError(f"{operation} failed (HRESULT 0x{result & 0xffffffff:08X})")


def _method(pointer,index,return_type,*args):
    table = ctypes.cast(pointer,ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(return_type,ctypes.c_void_p,*args)(table[index])


def _release(pointer):
    _method(pointer,2,ctypes.c_ulong)(pointer)


_MODE = 0x00000012  # STGM_DIRECT | STGM_READWRITE | STGM_SHARE_EXCLUSIVE


@contextmanager
def _storage(path):
    ole = ctypes.WinDLL("ole32")
    vp = ctypes.c_void_p
    ole.CoInitializeEx.argtypes = [vp,ctypes.c_ulong]
    ole.CoInitializeEx.restype = ctypes.c_long
    apartment = ole.CoInitializeEx(None,2)
    if apartment & 0xffffffff != 0x80010106:  # RPC_E_CHANGED_MODE means an existing apartment is available.
        _check(apartment,"CoInitializeEx")
    try:
        ole.StgOpenStorage.argtypes = [ctypes.c_wchar_p,vp,ctypes.c_ulong,vp,ctypes.c_ulong,ctypes.POINTER(vp)]
        ole.StgOpenStorage.restype = ctypes.c_long
        root = vp()
        _check(ole.StgOpenStorage(str(path),None,_MODE,None,0,ctypes.byref(root)),"StgOpenStorage")
        try:
            yield root
            _check(_method(root,9,ctypes.c_long,ctypes.c_ulong)(root,0),"IStorage.Commit")
        finally:
            _release(root)
    finally:
        if apartment >= 0:
            ole.CoUninitialize()


def _replace(root,parts,data):
    vp = ctypes.c_void_p
    ul = ctypes.c_ulong
    status = ctypes.c_long
    with ExitStack() as release:
        storage = root
        parents = []
        for part in parts[:-1]:
            child = vp()
            open_storage = _method(storage,6,status,ctypes.c_wchar_p,vp,ul,vp,ul,ctypes.POINTER(vp))
            _check(open_storage(storage,part,None,_MODE,None,0,ctypes.byref(child)),f"OpenStorage {part}")
            release.callback(_release,child)
            parents.append(child)
            storage = child
        stream = vp()
        open_stream = _method(storage,4,status,ctypes.c_wchar_p,vp,ul,ul,ctypes.POINTER(vp))
        _check(open_stream(storage,parts[-1],None,_MODE,0,ctypes.byref(stream)),f"OpenStream {parts[-1]}")
        try:
            _check(_method(stream,6,status,ctypes.c_ulonglong)(stream,len(data)),"IStream.SetSize")
            write = _method(stream,4,status,vp,ul,ctypes.POINTER(ul))
            for offset in range(0,len(data),1024*1024):
                block = data[offset:offset+1024*1024]
                written = ul()
                _check(write(stream,ctypes.c_char_p(block),len(block),ctypes.byref(written)),"IStream.Write")
                if written.value != len(block):
                    raise OSError("Structured storage reported a short stream write")
            _check(_method(stream,8,status,ul)(stream,0),"IStream.Commit")
        finally:
            _release(stream)
        for parent in reversed(parents):
            _check(_method(parent,9,status,ul)(parent,0),"IStorage.Commit")


def rewrite_streams(source,destination,replacements):
    """Atomically publish a new file. Keys are existing case-exact paths (tuples or slash-separated strings)."""
    if os.name!="nt":
        raise OSError("Variable-size native Altium writeback requires Windows structured storage")
    source,target = Path(source).resolve(strict=True),Path(destination).resolve()
    if source==target or target.exists():
        raise FileExistsError(f"Choose a new output file, distinct from the saved source: {target}")
    edits = {}
    for key,data in replacements.items():
        parts = tuple(key.split("/")) if isinstance(key,str) else tuple(key)
        if not parts or any(not isinstance(p,str) or not p or "\0" in p for p in parts) or parts in edits:
            raise ValueError(f"Invalid or repeated compound stream path: {key!r}")
        if not isinstance(data,(bytes,bytearray,memoryview)):
            raise TypeError(f"Expected a binary stream payload: {key!r}")
        edits[parts] = bytes(data)
    target.parent.mkdir(parents=True,exist_ok=True)
    handle,pending = tempfile.mkstemp(dir=target.parent,prefix=".boardlab-cfb-",suffix=".tmp")
    os.close(handle)
    pending = Path(pending)
    try:
        shutil.copyfile(source,pending)
        original_hash = _file_hash(pending)
        before,containers = _inventory(pending)
        missing = edits.keys()-before.keys()
        if missing:
            raise KeyError(f"Compound stream does not exist: {sorted(missing)!r}")
        expected = {p:(len(v),hashlib.sha256(v).hexdigest()) for p,v in edits.items()}
        changed = [p for p in edits if before[p]!=expected[p]]
        if changed:
            with _storage(pending) as root:
                for parts in changed:
                    _replace(root,parts,edits[parts])
        after,remaining = _inventory(pending)
        if after != {**before,**expected} or remaining!=containers:
            raise ValueError("Independent compound reader detected a stream, storage or class-ID mismatch")
        if _file_hash(source)!=original_hash:
            raise OSError("Source changed during writeback; retry from the newly saved document")
        new_hash = _file_hash(pending)
        # Windows rename fails if a concurrent writer has published the destination in the meantime.
        os.rename(pending,target)
        return dict(source_sha256=original_hash,output_sha256=new_hash,stream_count=len(before),
                    unchanged_stream_count=len(before)-len(changed),
                    changed_streams=[dict(path=list(p),before_bytes=before[p][0],after_bytes=after[p][0],
                                          before_sha256=before[p][1],after_sha256=after[p][1]) for p in changed])
    finally:
        pending.unlink(missing_ok=True)
