"""Capture real KiCad schematic and layout edits to a replayable timeline."""
import argparse
import hashlib
from pathlib import Path
import sys
import time
import webbrowser
from timeline import Timeline


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project",type=Path,help="Project basename, .kicad_pro or .kicad_pcb (may be created later)")
    parser.add_argument("--out",type=Path,required=True)
    parser.add_argument("--view",action="store_true")
    args=parser.parse_args()
    output=args.out.resolve()
    output.mkdir(parents=True,exist_ok=False)
    live=Timeline(output,Path(sys.executable).with_name("kicad-cli.exe"))
    if args.view: webbrowser.open((output/"viewer.html").as_uri())
    from headless_runtime import install_headless_guard
    install_headless_guard()
    root=args.project.resolve()
    seen={}
    try:
        while True:
            # Include child-sheet changes when replotting the root.
            for suffix in (".kicad_sch",".kicad_pcb"):
                path=root.with_suffix(suffix)
                if not path.exists(): continue
                files=sorted(root.parent.rglob("*"+suffix)) if suffix==".kicad_sch" else [path]
                digest=hashlib.sha256()
                for f in files:
                    if output in f.parents or "boardlab-runs" in f.parts: continue
                    digest.update(str(f).encode())
                    digest.update(f.read_bytes())
                key=digest.digest()
                if seen.get(path)!=key:
                    live.capture(path,"Schematic saved" if suffix==".kicad_sch" else "Layout saved")
                    seen[path]=key
            time.sleep(1)
    except KeyboardInterrupt:
        live.emit("Recording stopped")

if __name__=="__main__":
    main()
