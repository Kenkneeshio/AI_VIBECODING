"""Gerber-to-FDTD analysis of the current board with explicit port and dielectric data."""
import csv
import json
import math
import os
from pathlib import Path
import re
import subprocess
import worker_process
import time


def _data(value, base):
    return json.loads((base / value).read_text(encoding="utf-8-sig")) if isinstance(value,str) else value


def run_gerber2ems(board_path, folder, config, cli, on_progress=None):
    import pcbnew

    board_path = Path(board_path).resolve()
    work = Path(folder) / "gerber2ems"
    work.mkdir()  # Reusing old Gerbers or solve results would invalidate the measurements.
    fab = work / "fab"
    fab.mkdir()
    sim = _data(config["simulation"],board_path.parent)
    stack = _data(config["stackup"],board_path.parent)
    ports = sim["ports"]
    num_excitations = sum(bool(p.get("excite")) for p in ports)
    if not num_excitations:
        raise ValueError("Select at least one gerber2ems excitation port")
    layers = [layer["name"] for layer in stack["layers"] if layer["type"]=="copper"]
    board = pcbnew.LoadBoard(str(board_path))
    expected = [board.GetLayerName(k) for k in board.GetEnabledLayers().CuStack()]
    if layers != expected:
        raise ValueError(f"Stackup copper layer order must match the candidate board: {expected}")
    box = board.GetBoardEdgesBoundingBox()
    if not box.GetWidth() or not box.GetHeight():
        raise ValueError("Field extraction requires an Edge.Cuts boundary")
    origin = pcbnew.VECTOR2I(box.GetLeft(),box.GetBottom())
    board.GetDesignSettings().SetAuxOrigin(origin)
    staged = work / board_path.name
    pcbnew.SaveBoard(str(staged),board)
    layers_arg = ",".join(layers+["Edge.Cuts"])
    # Drill, positions and copper must all use the same lower-left origin.
    pos = fab / "field-pos.csv"
    def export(args):
        p = worker_process.run([str(cli),"pcb","export",*args,str(staged)],capture_output=True,
                           text=True,errors="replace",timeout=120)
        if p.returncode:
            raise RuntimeError("KiCad field export failed: "+ (p.stderr or p.stdout))
    export(["gerbers","--no-protel-ext","--use-drill-file-origin","--layers",layers_arg,"-o",str(fab)])
    export(["drill","--drill-origin","plot","--excellon-separate-th","-o",str(fab)])
    locations = config.get("port_locations")
    if locations is not None:
        if len(locations)!=len(ports):
            raise ValueError("port_locations must identify each simulation port in its configured order")
        with pos.open("w",newline="",encoding="utf-8") as file:
            writer = csv.writer(file)
            writer.writerow(["Ref","Val","Package","PosX","PosY","Rot","Side"])
            for i,p in enumerate(locations,1):
                x = float(p["x_mm"])-pcbnew.ToMM(origin.x)
                y = pcbnew.ToMM(origin.y)-float(p["y_mm"])
                rot = float(p["rotation_deg"])
                if not (0 <= x <= pcbnew.ToMM(box.GetWidth()) and 0 <= y <= pcbnew.ToMM(box.GetHeight())
                        and math.isfinite(rot) and rot % 90 == 0):
                    raise ValueError(f"Invalid port {i} board position or rotation")
                writer.writerow([f"SP{i}","Simulation_Port","Simulation_Port",x,y,rot,"top"])
    else:
        export(["pos","--format","csv","--units","mm","--use-drill-file-origin","-o",str(pos)])
    (fab / "stackup.json").write_text(json.dumps(stack),encoding="utf-8")
    (work / "simulation.json").write_text(json.dumps(sim),encoding="utf-8")
    base = Path(os.environ.get("BOARDLAB_ELECTRICAL_RUNTIME",Path(__file__).resolve().parent / "tool-data/electrical-runtime"))
    rt = Path(config.get("openems_dir",base/"openEMS/openEMS")).resolve()
    gerbv = Path(config.get("gerbv_dir",base/"gerbv")).resolve()
    exe = Path(config.get("executable",base/"ems-env/Scripts/gerber2ems.exe")).resolve()
    env = dict(os.environ,OPENEMS_INSTALL_PATH=str(rt),MPLBACKEND="Agg",PYTHON_CPU_COUNT="2",
               OMP_NUM_THREADS="2",OPENBLAS_NUM_THREADS="1",PATH=os.pathsep.join([str(rt),str(gerbv),os.environ["PATH"]]))
    log = work / "console.txt"
    deadline = time.monotonic() + float(config.get("timeout_s",1800))
    seen = 0
    with log.open("wb") as out:
        proc = worker_process.popen([str(exe),"-a"],cwd=work,stdout=out,stderr=subprocess.STDOUT,env=env)
        try:
            while proc.poll() is None:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"gerber2ems timed out. See {log}")
                if on_progress:
                    with log.open("rb") as reader:
                        reader.seek(seen)
                        for line in reader:
                            if not line.endswith(b"\n"):
                                break
                            seen = reader.tell()
                            msg = line.decode("utf-8","replace").strip()
                            if "Timestep:" in msg or "[INFO]" in msg:
                                on_progress("gerber2ems",msg)
                time.sleep(.4)
        finally:
            if proc.poll() is None:
                # The launcher, Python and its workers are separate OS processes.
                if os.name == "nt":
                    worker_process.run(["taskkill","/PID",str(proc.pid),"/T","/F"],capture_output=True)
                else:
                    proc.kill()
                proc.wait()
    logtext = log.read_text(encoding="utf-8",errors="replace")
    if proc.returncode or re.search(r"\[ERROR\]|Traceback \(most recent",logtext):
        raise RuntimeError("gerber2ems failed. See "+str(log))
    decay = re.findall(r"RunFDTD: end-criteria of [^\n]+? reached after",logtext,re.I)
    converged = ("before the end-criteria" not in logtext.lower() and len(decay)==num_excitations)
    results = work / "ems/results"
    curves = []
    bounds = {}
    files = sorted(results.glob("Port_*_data.csv"))
    if len(files)<num_excitations:
        raise ValueError("Missing port response CSV")
    for f in files:
        with f.open(encoding="utf-8-sig") as src:
            rows = list(csv.DictReader(src))
        if not rows:
            raise ValueError("Empty port response CSV")
        freq = [float(r["Frequency [MHz]"])*1e6 for r in rows]
        if not all(math.isfinite(v) for v in freq):
            raise ValueError("Invalid frequency scale")
        ii = sorted({round(i*(len(rows)-1)/511) for i in range(512)})
        for col in rows[0]:
            m = re.fullmatch(r"\|S(\d+)-(\d+)\| \[-\]",col)
            if not m:
                continue
            name = f"S{int(m[1])+1},{int(m[2])+1}"
            vals = [float(r[col]) for r in rows]
            if not all(v>=0 and math.isfinite(v) for v in vals):
                raise ValueError("Nonfinite or negative S magnitude")
            # Numerical display floor, -300 dB.
            db = [20 * math.log10(max(v,1e-15)) for v in vals]
            bounds[name] = {"min_db":min(db),"max_db":max(db)}
            curves.append(dict(name=name,x=[freq[i] for i in ii],y=[db[i] for i in ii]))
    if not curves:
        raise ValueError("No measured S-parameter columns")
    violations = []
    for n,limit in config.get("limits_db",{}).items():
        if not limit or set(limit)-{"min","max"} or not all(math.isfinite(float(x)) for x in limit.values()):
            raise ValueError(f"Invalid band-wide dB bounds for {n}")
        if (n not in bounds or bounds[n]["min_db"] < float(limit.get("min",-math.inf))
                or bounds[n]["max_db"] > float(limit.get("max",math.inf))):
            violations.append(n)
    path = Path(folder)/"gerber2ems-curves.json"
    path.write_text(json.dumps(dict(x_label="Frequency (Hz)",y_label="Magnitude (dB)",series=curves)),
                    encoding="utf-8")
    return dict(name="gerber2ems",status="pass" if converged and not violations else "fail",
                detail=f"Gerber FDTD extracted {len(curves)} responses. " +
                       ("Energy-decay termination satisfied." if converged else "Convergence requires review.") +
                       (f" Failed response limits: {violations}." if violations else ""),
                measured_bounds=bounds,converged=converged,log=str(log),curves=str(path),
                touchstone=[str(p) for p in sorted(results.glob("*.s*p"))],
                origin_kicad_mm=[pcbnew.ToMM(origin.x),pcbnew.ToMM(origin.y)],
                warning_lines=[l for l in logtext.splitlines() if "warning" in l.lower()][:30])
