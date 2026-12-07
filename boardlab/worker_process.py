"""Start BoardLab batch tools without creating console windows on Windows."""
import os
import subprocess
import uuid


_desktop_handle = None


def isolate_windows_worker():
    """Attach this batch worker's main thread to a private Windows desktop before GUI imports."""
    global _desktop_handle
    if os.name != "nt" or _desktop_handle is not None:
        return
    import ctypes
    from ctypes import wintypes as w

    user = ctypes.WinDLL("user32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    user.CreateDesktopW.argtypes = [w.LPCWSTR, w.LPCWSTR, w.LPVOID, w.DWORD, w.DWORD, w.LPVOID]
    user.CreateDesktopW.restype = w.HANDLE
    user.SetThreadDesktop.argtypes = [w.HANDLE]
    user.CloseDesktop.argtypes = [w.HANDLE]
    name = os.environ.get("BOARDLAB_WORKER_DESKTOP","")
    if not name.startswith("BoardLab") or "\\" in name:
        name = "BoardLab-" + uuid.uuid4().hex
    handle = user.CreateDesktopW(name, None, None, 0, 0x000F01FF, None)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    if not user.SetThreadDesktop(handle):
        error = ctypes.get_last_error()
        user.CloseDesktop(handle)
        raise ctypes.WinError(error)
    _desktop_handle = handle
    os.environ["BOARDLAB_WORKER_DESKTOP"] = name
    os.environ["PYTHONFAULTHANDLER"] = "1"
    kernel.SetErrorMode(kernel.GetErrorMode() | 0x0001 | 0x0002 | 0x8000)


def prepare_kicad_worker():
    isolate_windows_worker()
    from headless_runtime import install_headless_guard
    return install_headless_guard()


def _background(kwargs):
    if os.name == "nt":
        kwargs["creationflags"] = kwargs.get("creationflags", 0) | subprocess.CREATE_NO_WINDOW
        info = kwargs["startupinfo"].copy() if kwargs.get("startupinfo") else subprocess.STARTUPINFO()
        info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        info.wShowWindow = subprocess.SW_HIDE
        kwargs["startupinfo"] = info
    return kwargs


def run(*args, **kwargs):
    return subprocess.run(*args, **_background(kwargs))


def popen(*args, **kwargs):
    return subprocess.Popen(*args, **_background(kwargs))


def failure_message(code, output):
    """Show the process result even when the native worker left no traceback."""
    lines = [line for line in output.splitlines() if line.strip()
             and not line.startswith("Adding duplicate image handler for ")]
    status = f"Worker exited {code}"
    if os.name == "nt":
        status += f" (0x{code & 0xffffffff:08X})"
    assertions=[line for line in lines if "BoardLab native wx assertion:" in line]
    if assertions:
        return status+". "+assertions[-1]
    start=next((i for i,line in enumerate(lines) if "Windows fatal exception:" in line),None)
    if start is not None:
        return status+". "+"\n".join(lines[start:start+8])[:1200]
    return status + (". " + "\n".join(lines[-8:])[-1200:] if lines else ".")
