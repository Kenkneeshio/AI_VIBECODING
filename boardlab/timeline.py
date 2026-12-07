"""Append-only run history with an offline-compatible live and replay viewer."""
import json
import os
from pathlib import Path
import shutil
import worker_process
import time


class Timeline:
    def __init__(self, folder, cli):
        self.folder = Path(folder)
        self.assets = self.folder / "frames"
        self.assets.mkdir(parents=True, exist_ok=True)
        self.cli = str(cli)
        self.start = time.monotonic()
        self.events = []
        shutil.copyfile(Path(__file__).with_name("viewer.html"), self.folder / "viewer.html")
        self.emit("Run started")

    def emit(self, title, asset=None, detail="", data=None):
        event = dict(t=round(time.monotonic()-self.start,2),title=title,detail=detail,
                     asset=asset.relative_to(self.folder).as_posix() if asset else "",data=data)
        self.events.append(event)
        serialized = json.dumps(self.events,allow_nan=False)
        for name, content in [("timeline.js","window.receiveTimeline("+serialized+");"),("timeline.json",serialized)]:
            dest = self.folder / name
            temp = dest.with_suffix(".tmp")
            temp.write_text(content,encoding="utf-8")
            os.replace(temp,dest)

    def capture(self, path, title):
        path = Path(path)
        dest = self.assets / f"{len(self.events):05d}"
        if path.suffix == ".kicad_sch":
            dest.mkdir()
            cmd = ["sch","export","svg","--exclude-drawing-sheet","-o",str(dest)]
        else:
            import pcbnew
            board=pcbnew.LoadBoard(str(path))
            layers=[pcbnew.LayerName(n) for n in board.GetEnabledLayers().CuStack()]
            dest = dest.with_suffix(".svg")
            cmd = ["pcb","export","svg","--mode-single","--page-size-mode","2",
                   "--layers",",".join(layers+["F.SilkS","Edge.Cuts"]),"-o",str(dest)]
        proc = worker_process.run([self.cli,*cmd,str(path)],capture_output=True,text=True,errors="replace")
        images = sorted(dest.glob("*.svg")) if dest.is_dir() else [dest]
        if proc.returncode or not images or not all(p.is_file() for p in images):
            self.emit(title,detail="Image export failed. "+proc.stderr[-500:])
            return
        for img in images:
            self.emit(title if len(images)==1 else title+" · "+img.stem,img)
