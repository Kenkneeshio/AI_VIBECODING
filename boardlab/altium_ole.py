"""Use the pinned pure-Python OLE2 reader shipped with the BoardLab plugin."""
import hashlib
from pathlib import Path
import sys


WHEEL=Path(__file__).resolve().parent/"vendor/altium/olefile-0.47-py2.py3-none-any.whl"
SHA256="543c7da2a7adadf21214938bb79c83ea12b473a4b6ee4ad4bf854e7715e13d1f"


def open_ole(path):
    if str(WHEEL) not in sys.path:
        if hashlib.sha256(WHEEL.read_bytes()).hexdigest()!=SHA256:
            raise ValueError("Bundled olefile dependency failed its digest check")
        sys.path.insert(0,str(WHEEL))
    import olefile
    if olefile.__version__!="0.47":
        raise RuntimeError("Altium import requires the pinned olefile 0.47 reader")
    return olefile.OleFileIO(str(path),raise_defects=olefile.DEFECT_INCORRECT)
