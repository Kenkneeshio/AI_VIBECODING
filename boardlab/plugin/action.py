import datetime
import os
from pathlib import Path
import subprocess
import uuid

import pcbnew
import wx


class BoardLabAction(pcbnew.ActionPlugin):
    def defaults(self):
        self.name = "BoardLab · Route, simulate and compare"
        self.category = "Routing"
        self.description = "Run the saved project's BoardLab profile and follow the live timeline"
        self.show_toolbar_button = False

    def Run(self):
        board = Path(pcbnew.GetBoard().GetFileName())
        if not board.is_file():
            wx.MessageBox("Save the board first.", "BoardLab")
            return
        if wx.MessageBox("Run BoardLab on the last saved project in a new run folder?",
                         "BoardLab",wx.YES_NO|wx.ICON_QUESTION)!=wx.YES:
            return
        suite = Path(__file__).resolve().parent
        # pcbnew is embedded in pcbnew.exe. Use KiCad's separate interpreter.
        python = Path(pcbnew.__file__).resolve()
        python = next((d/"python.exe" for d in python.parents if (d/"python.exe").is_file()),None)
        if not python:
            wx.MessageBox("KiCad's bundled python.exe could not be located.", "BoardLab")
            return
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")+"-"+uuid.uuid4().hex[:6]
        cmd=[str(python),str(suite/"boardlab.py"),str(board),"--out",str(board.parent/"boardlab-runs"/stamp),"--view"]
        profile=board.parent/"boardlab.json"
        if profile.exists():
            cmd.extend(["--config",str(profile)])
        env=os.environ.copy()
        for key in ("PYTHONHOME","PYTHONPATH"): env.pop(key,None)
        gpu=suite/"gpu-python.txt"
        if gpu.exists(): env.setdefault("BOARDPILOT_GPU_PYTHON",gpu.read_text(encoding="utf-8").strip())
        origin=suite/"suite-root.txt"
        if origin.exists():
            data=Path(origin.read_text(encoding="utf-8").strip())/"tool-data"
            kipi=data/"extra"/"KiPI"
            env.setdefault("BOARDLAB_KIPI_SOURCE",str(kipi/"source"/"KiPI-HEAD"))
            env.setdefault("BOARDLAB_KIPI_PYTHON",str(kipi/"env"/"Scripts"/"python.exe"))
            env.setdefault("LTSPICE_EXE",str(data/"vendor"/"ltspice"/"runtime"/"LTspice.exe"))
            env.setdefault("BOARDLAB_ELECTRICAL_RUNTIME",str(data/"electrical-runtime"))
        subprocess.Popen(cmd,env=env,creationflags=subprocess.CREATE_NO_WINDOW)
