"""Build the verified atlc 4.6.1 source on Windows using Git Bash and a MinGW-w64 GCC."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive",type=Path,default=Path(__file__).resolve().parents[2]/
                        "tool-data/extra/atlc/atlc_4.6.1.orig.tar.bz2")
    parser.add_argument("--gcc",default=shutil.which("gcc") or "gcc")
    parser.add_argument("--bash",default="C:/Program Files/Git/bin/bash.exe")
    parser.add_argument("--destination",type=Path,default=Path(os.environ["LOCALAPPDATA"])/
                        "KiCadCircuitSuite/tools/atlc/atlc.exe")
    a=parser.parse_args()
    sha=hashlib.sha256(a.archive.read_bytes()).hexdigest()
    if sha!="0ad8f9bb2a9c59ed452ffd8fdbad85a53d0c3022e69d479caa4ab9c0a6841321":
        raise ValueError("Unexpected atlc 4.6.1 archive digest")
    dest=a.destination.resolve()
    dest.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        with tarfile.open(a.archive) as src:
            src.extractall(tmp,filter="data")
        build=Path(tmp)/"atlc-4.6.1"
        env=dict(os.environ,ATLC_GCC=str(Path(a.gcc).resolve()))
        configure='export PATH=/usr/bin:/mingw64/bin:$PATH; export CC="$(cygpath -u "$ATLC_GCC")"; /usr/bin/sh configure --disable-dependency-tracking CFLAGS="-O3 -fcommon -std=gnu99"'
        subprocess.run([a.bash,"-c",configure],env=env,cwd=build,check=True)
        makefile=(build/"src/Makefile.am").read_text()
        section=makefile.split("atlc_SOURCES = ",1)[1].split("atlc_CPPFLAGS",1)[0]
        sources=["src/"+name for name in re.findall(r"[A-Za-z0-9_]+\.c\b",section)]
        exe=Path(tmp)/"atlc.exe"
        subprocess.run([a.gcc,"-I.","-Isrc","-std=gnu99","-O3","-fcommon","-o",str(exe),*sources,"-lm"],cwd=build,check=True)
        os.replace(exe,dest)
    print(dest)


if __name__=="__main__":
    main()
