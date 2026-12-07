"""Process-local wx assertion and logging policy for standalone KiCad Python workers."""
import ctypes
from contextlib import contextmanager
import os
from pathlib import Path
import re
import sys


ASSERT_EXIT_CODE = 86
_ASSERT_SLOT = "?wxTheAssertHandler@@3P6AXAEBVwxString@@H000@ZEA"
_WIDE_TEXT = "?wc_str@wxString@@QEBAPEB_WXZ"
_BASE_NAME = re.compile(r"wxbase\d+u(?:d)?_vc_x64(?:_custom)?\.dll", re.I)
_native_handles = {}
_wx_logger = None
_altium_layer_warnings = None


@contextmanager
def report_optional_altium_layers():
    """Only for the KiCad 9 Altium worker's LoadBoard call. The upstream branch continues."""
    global _altium_layer_warnings
    previous=_altium_layer_warnings
    warnings=[]
    _altium_layer_warnings=warnings
    try:
        yield warnings
    finally:
        _altium_layer_warnings=previous


def _module_path(kernel, handle):
    buffer = ctypes.create_unicode_buffer(32768)
    if not kernel.GetModuleFileNameW(ctypes.c_void_p(handle), buffer, len(buffer)):
        raise ctypes.WinError()
    return Path(buffer.value)


def _loaded_bases(kernel):
    enum = kernel.K32EnumProcessModules
    enum.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p), ctypes.c_ulong,
                     ctypes.POINTER(ctypes.c_ulong))
    enum.restype = ctypes.c_int
    capacity = 256
    while True:
        handles = (ctypes.c_void_p*capacity)()
        needed = ctypes.c_ulong()
        if not enum(ctypes.c_void_p(-1),handles,ctypes.sizeof(handles),ctypes.byref(needed)):
            raise ctypes.WinError()
        if needed.value <= ctypes.sizeof(handles):
            return [path for h in handles[:needed.value//ctypes.sizeof(ctypes.c_void_p)]
                    if _BASE_NAME.fullmatch((path:=_module_path(kernel,h)).name)]
        capacity = needed.value//ctypes.sizeof(ctypes.c_void_p)+32


def _bind_assertion(path):
    path = Path(path).resolve()
    if path not in _native_handles:
        dll = ctypes.CDLL(str(path))
        # KiCad 9's MSVC x64 wxWidgets exports the public handler variable and wxString::wc_str().
        # Use its own conversion function so no Python code assumes a C++ string layout.
        slot = ctypes.c_void_p.in_dll(dll,_ASSERT_SLOT)
        wide = getattr(dll,_WIDE_TEXT)
        wide.argtypes,wide.restype = [ctypes.c_void_p],ctypes.c_wchar_p
        write,quit_process,exit_code = os.write,os._exit,ASSERT_EXIT_CODE
        callback_type = ctypes.CFUNCTYPE(None,ctypes.c_void_p,ctypes.c_int,ctypes.c_void_p,
                                        ctypes.c_void_p,ctypes.c_void_p)

        @callback_type
        def failed(file, line, function, condition, message):
            recovered=False
            try:
                text = [(wide(ptr) or "")[:4096] if ptr else "" for ptr in (file,function,condition,message)]
                if (_altium_layer_warnings is not None and line==1194 and
                    text[0].replace("\\","/").endswith("/pcbnew/pcb_io/altium/altium_pcb.cpp") and
                    text[1]=="ALTIUM_PCB::remapUnsureLayers" and text[2] in ('"Assert failure"',"Assert failure") and
                    text[3]=="Unexpected Layer ID"):
                    _altium_layer_warnings.append("Unmapped Altium layer descriptor skipped by KiCad")
                    recovered=True
                    return
                detail = f"BoardLab native wx assertion: {text[0]}:{line} in {text[1]}: {text[2]} | {text[3]}\n"
                write(2,detail.encode("utf-8","backslashreplace"))
            finally:
                # A wx assertion means the operation cannot safely continue. Python exceptions raised
                # out of ctypes callbacks are swallowed, so terminate this disposable worker directly.
                if not recovered:
                    quit_process(exit_code)

        _native_handles[path] = dll,slot,failed
    _,slot,failed = _native_handles[path]
    slot.value = ctypes.cast(failed,ctypes.c_void_p).value


def install_headless_guard():
    """Install in a standalone KiCad Python worker, before using pcbnew. Never call from an editor plugin."""
    global _wx_logger
    if os.name != "nt":
        return {"status":"unsupported","reason":"Native assertion hook targets KiCad's Windows x64 wx ABI"}
    kernel = ctypes.WinDLL("kernel32",use_last_error=True)
    kernel.GetModuleFileNameW.argtypes = [ctypes.c_void_p,ctypes.c_wchar_p,ctypes.c_ulong]
    kernel.GetModuleFileNameW.restype = ctypes.c_ulong
    image = _module_path(kernel,None)
    if not re.fullmatch(r"python(?:w|[0-9.]*)?\.exe",image.name,re.I):
        raise RuntimeError(f"BoardLab native guard requires a standalone Python worker: {image}")
    candidates = [p for p in image.parent.glob("wxbase*.dll") if _BASE_NAME.fullmatch(p.name)]
    if ctypes.sizeof(ctypes.c_void_p)!=8 or len(candidates)!=1:
        raise RuntimeError(f"Expected one supported KiCad x64 wx base library beside {image}")
    _bind_assertion(candidates[0])
    import wx
    if _wx_logger is None:
        _wx_logger = wx.LogStderr()
    wx.Log.SetActiveTarget(_wx_logger)
    import pcbnew  # Initialize KiCad before confirming which actual wx runtimes and handlers it loaded.
    bases = _loaded_bases(kernel)
    if candidates[0].resolve() not in {p.resolve() for p in bases}:
        raise RuntimeError("The KiCad wx runtime is missing from the worker module inventory")
    for path in bases:
        _bind_assertion(path)
    wx.Log.SetActiveTarget(_wx_logger)
    return {"status":"installed","image":str(image),"wx_base":[str(p) for p in bases],
            "pcbnew":str(pcbnew.__file__),"assert_exit_code":ASSERT_EXIT_CODE}
