"""Windows KiCad native assertion tests. All child code runs on a fresh, noninteractive desktop."""
import ctypes
from ctypes import wintypes as w
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
import uuid


ROOT = Path(__file__).resolve().parents[1]
KICAD_PY = Path(os.getenv("BOARDLAB_KICAD_PYTHON","C:/Program Files/KiCad/9.0/bin/python.exe"))
CHILD = r"""
import ctypes,json,os,sys
from ctypes import wintypes as w
from pathlib import Path
if sys.argv[1:2]==["--boardlab-worker"]:
    del sys.argv[1]
    root,desktop,mode=os.environ["BOARDLAB_TEST_ROOT"],os.environ["BOARDLAB_TEST_DESKTOP"],"cli_worker"
else:
    root,desktop,mode=sys.argv[1:]
sys.path.insert(0,root)
u=ctypes.WinDLL("user32",use_last_error=True)
k=ctypes.WinDLL("kernel32")
u.GetThreadDesktop.argtypes=[w.DWORD]
u.GetThreadDesktop.restype=w.HANDLE
u.GetUserObjectInformationW.argtypes=[w.HANDLE,ctypes.c_int,w.LPVOID,w.DWORD,ctypes.POINTER(w.DWORD)]
def verify_desktop(expected):
    buf=ctypes.create_unicode_buffer(256); size=w.DWORD()
    ok=u.GetUserObjectInformationW(u.GetThreadDesktop(k.GetCurrentThreadId()),2,buf,ctypes.sizeof(buf),ctypes.byref(size))
    if not ok or buf.value!=expected or not expected.startswith("BoardLabGuardTest_"):
        raise RuntimeError("Native assertion test refused outside its unique private desktop")
verify_desktop(desktop)
original=Path(root)/"examples/manufacturing/assembly.kicad_pcb"
if mode=="cli":
    import boardlab
    os.environ.update(BOARDLAB_TEST_ROOT=root,BOARDLAB_TEST_DESKTOP=desktop,BOARDLAB_WORKER_DESKTOP=desktop+"_Batch")
    # Use this temporary driver only as the worker entry, leaving the supervisor, logging,
    # argument parsing, isolation, crash detection, timeline and reports under test unmodified.
    boardlab.__file__=str(Path(__file__).resolve())
    sys.argv=[__file__,str(original),"--out",str(Path.cwd()/"job")]
    sys.exit(boardlab.main())
if mode=="cli_worker":
    import boardlab
    def fault(args,output,*args_unused):
        import pcbnew
        verify_desktop(desktop+"_Batch")
        loaded=pcbnew.LoadBoard(str(args.board))
        saved=output/"disposable.kicad_pcb"
        if not pcbnew.SaveBoard(str(saved),loaded):
            raise RuntimeError("Failed to save disposable test board")
        loaded=pcbnew.LoadBoard(str(saved))
        print("Reopened saved native board",saved.name,len(list(loaded.GetFootprints())),"footprints on",desktop+"_Batch",flush=True)
        via=pcbnew.PCB_VIA(loaded)
        loaded.Add(via)
        via.GetWidth()
        raise AssertionError("native assertion unexpectedly returned")
    boardlab.run=fault
    sys.exit(boardlab.main(worker=True))
from headless_runtime import install_headless_guard
meta=install_headless_guard();print(json.dumps(dict(desktop=desktop,**meta)),flush=True)
import wx,pcbnew
board=pcbnew.BOARD()
via=pcbnew.PCB_VIA(board)
via.SetViaType(pcbnew.VIATYPE_THROUGH)
via.SetPosition(pcbnew.VECTOR2I(1000000,2000000))
board.Add(via)
if mode=="warning":
    wx.LogWarning("BOARDLAB-WX-WARNING-PROBE")
    print(f"front via diameter {via.GetWidth(pcbnew.F_Cu)}",flush=True)
elif mode=="assert":
    lib=ctypes.CDLL(meta["wx_base"][0])
    failure=getattr(lib,"?wxOnAssert@@YAXPEBDH000@Z")
    failure.argtypes=[ctypes.c_char_p,ctypes.c_int,ctypes.c_char_p,ctypes.c_char_p,ctypes.c_char_p]
    failure.restype=None
    failure(b"boardlab_native_probe.cpp",731,b"private_probe",b"probe_condition",b"synthetic unit test")
    raise AssertionError("native assertion unexpectedly returned")
elif mode=="invalid_via":
    via.GetWidth()
    raise AssertionError("this KiCad version permitted argumentless via width")
"""


class _Startup(ctypes.Structure):
    _fields_ = [("cb",w.DWORD),("reserved",w.LPWSTR),("desktop",w.LPWSTR),("title",w.LPWSTR),
                *[(n,w.DWORD) for n in ("x","y","width","height","cx","cy","fill","flags")],
                ("show",w.WORD),("cbReserved2",w.WORD),("reserved2",w.LPVOID),
                ("stdin",w.HANDLE),("stdout",w.HANDLE),("stderr",w.HANDLE)]


class _Process(ctypes.Structure):
    _fields_ = [("process",w.HANDLE),("thread",w.HANDLE),("pid",w.DWORD),("tid",w.DWORD)]


def private_probe(mode, evidence_dir=None):
    import msvcrt
    kernel = ctypes.WinDLL("kernel32",use_last_error=True)
    user = ctypes.WinDLL("user32",use_last_error=True)
    user.CreateDesktopW.argtypes = [w.LPCWSTR,w.LPCWSTR,w.LPVOID,w.DWORD,w.DWORD,w.LPVOID]
    user.CreateDesktopW.restype = w.HANDLE
    user.CloseDesktop.argtypes = [w.HANDLE]
    kernel.CreateProcessW.argtypes = [w.LPCWSTR,w.LPWSTR,w.LPVOID,w.LPVOID,w.BOOL,w.DWORD,w.LPVOID,w.LPCWSTR,
                                       ctypes.POINTER(_Startup),ctypes.POINTER(_Process)]
    kernel.CloseHandle.argtypes = [w.HANDLE]
    kernel.WaitForSingleObject.argtypes = [w.HANDLE,w.DWORD]
    kernel.TerminateProcess.argtypes = [w.HANDLE,w.UINT]
    kernel.GetExitCodeProcess.argtypes = [w.HANDLE,ctypes.POINTER(w.DWORD)]
    callback_type = ctypes.WINFUNCTYPE(w.BOOL,w.HWND,w.LPARAM)
    user.EnumDesktopWindows.argtypes = [w.HANDLE,callback_type,w.LPARAM]
    user.IsWindowVisible.argtypes = [w.HWND]
    user.GetWindowTextW.argtypes = [w.HWND,w.LPWSTR,ctypes.c_int]
    name = "BoardLabGuardTest_" + uuid.uuid4().hex
    desk = user.CreateDesktopW(name,None,None,0,0x10000000,None)
    if not desk:
        raise ctypes.WinError(ctypes.get_last_error())
    batch = None
    try:
        if mode=="cli":
            batch = user.CreateDesktopW(name+"_Batch",None,None,0,0x10000000,None)
            if not batch:
                raise ctypes.WinError(ctypes.get_last_error())
        with tempfile.TemporaryDirectory() as temp:
            p = Path(temp)
            script = p/"child.py"
            script.write_text(CHILD,encoding="utf-8")
            si = _Startup()
            si.cb,si.desktop,si.flags,si.show = ctypes.sizeof(si),name,0x101,0
            proc = _Process()
            with open(os.devnull,"rb") as src, (p/"stdout").open("wb") as stdout, (p/"stderr").open("wb") as stderr:
                handles = [msvcrt.get_osfhandle(f.fileno()) for f in (src,stdout,stderr)]
                si.stdin,si.stdout,si.stderr = handles
                for handle in handles:
                    os.set_handle_inheritable(handle,True)
                cmd = subprocess.list2cmdline([str(KICAD_PY),str(script),str(ROOT),name,mode])
                if not kernel.CreateProcessW(str(KICAD_PY),ctypes.create_unicode_buffer(cmd),None,None,True,
                                             0x08000000,None,str(p),ctypes.byref(si),ctypes.byref(proc)):
                    raise ctypes.WinError(ctypes.get_last_error())
            visible = set()
            @callback_type
            def windows(hwnd,_):
                if user.IsWindowVisible(hwnd):
                    title = ctypes.create_unicode_buffer(512)
                    user.GetWindowTextW(hwnd,title,len(title))
                    if title.value:
                        visible.add(title.value)
                return True
            try:
                end = time.monotonic()+45
                while kernel.WaitForSingleObject(proc.process,30)==258:
                    user.EnumDesktopWindows(desk,windows,0)
                    if batch:
                        user.EnumDesktopWindows(batch,windows,0)
                    if time.monotonic()>end:
                        kernel.TerminateProcess(proc.process,1)
                        kernel.WaitForSingleObject(proc.process,5000)
                        raise TimeoutError(f"Private KiCad worker hung. Visible windows: {visible}; "
                                           f"stderr: {(p/'stderr').read_text(errors='replace')[-800:]}")
                code = w.DWORD()
                if not kernel.GetExitCodeProcess(proc.process,ctypes.byref(code)):
                    raise ctypes.WinError()
            finally:
                kernel.CloseHandle(proc.thread)
                kernel.CloseHandle(proc.process)
            result = dict(mode=mode,exit_code=code.value,visible_windows=sorted(visible),
                        stdout=(p/"stdout").read_text(encoding="utf-8",errors="replace"),
                        stderr=(p/"stderr").read_text(encoding="utf-8",errors="replace"))
            if mode=="cli":
                for file in ("worker.log","report.json","report.md"):
                    location = p/"job"/file
                    if location.is_file():
                        result[file] = location.read_text(encoding="utf-8",errors="replace")
                        if evidence_dir:
                            dest=Path(evidence_dir)
                            dest.mkdir(parents=True,exist_ok=True)
                            shutil.copy2(location,dest/file)
            return result
    finally:
        if batch:
            user.CloseDesktop(batch)
        user.CloseDesktop(desk)


@unittest.skipUnless(os.name=="nt" and KICAD_PY.is_file(),"requires KiCad x64 for Windows")
class HeadlessRuntime(unittest.TestCase):
    def test_wx_warning_and_valid_via(self):
        result = private_probe("warning")
        self.assertEqual(result["exit_code"],0,result)
        self.assertIn("BOARDLAB-WX-WARNING-PROBE",result["stderr"])
        self.assertIn("front via diameter",result["stdout"])
        self.assertEqual(result["visible_windows"],[],result)

    def test_native_wx_assertion(self):
        result = private_probe("assert")
        self.assertEqual(result["exit_code"],86,result)
        for needle in ("boardlab_native_probe.cpp:731","private_probe","probe_condition","synthetic unit test"):
            self.assertIn(needle,result["stderr"])
        self.assertEqual(result["visible_windows"],[],result)

    def test_native_kicad_via_assertion(self):
        result = private_probe("invalid_via")
        self.assertEqual(result["exit_code"],86,result)
        self.assertIn("BoardLab native wx assertion",result["stderr"])
        self.assertIn("GetWidth",result["stderr"])
        self.assertEqual(result["visible_windows"],[],result)

    def test_production_worker_isolation_and_error_report(self):
        result = private_probe("cli")
        self.assertEqual(result["exit_code"],2,result)
        self.assertEqual(result["visible_windows"],[],result)
        self.assertIn("Reopened saved native board disposable.kicad_pcb 5 footprints",result["worker.log"])
        self.assertIn("_Batch",result["worker.log"])
        self.assertIn("PCB_VIA::GetWidth",result["worker.log"])
        report=json.loads(result["report.json"])
        self.assertEqual(report["status"],"error")
        self.assertEqual(report["worker_log"],"worker.log")
        self.assertIn("Worker exited 86",report["error"])
        self.assertIn("PCB_VIA::GetWidth",result["report.md"])
