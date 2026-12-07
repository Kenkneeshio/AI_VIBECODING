"""KiPI finite-element DC extraction from a saved KiCad board and named terminals."""
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import worker_process
import sys


def locations():
    root = Path(__file__).resolve().parent / "tool-data" / "extra" / "KiPI"
    return root / "source" / "KiPI-HEAD", root / "env" / "Scripts" / "python.exe"


def run_xyce(schematic, output, config, cli, timeout):
    """Run a KiCad export or a testbench with Xyce .PRINT output."""
    root = Path(os.environ.get("BOARDLAB_ELECTRICAL_RUNTIME",Path(__file__).resolve().parent / "tool-data/electrical-runtime"))
    exe = config.get("executable") or shutil.which("Xyce") or root / "Xyce/runtime/bin/Xyce.exe"
    work = Path(output).resolve() / "xyce"
    work.mkdir(exist_ok=True)
    deck = work / "model.cir"
    if config.get("netlist"):
        project = Path(schematic).resolve().parent if schematic else Path.cwd()
        source = (project / config["netlist"]).resolve(strict=True)
        cwd = source.parent
        deck.write_bytes(source.read_bytes())
    elif cli and schematic:
        source = Path(schematic).resolve(strict=True)
        cwd = source.parent
        exported = worker_process.run([str(cli),"sch","export","netlist","--format","spice","-o",str(deck),
                                   str(source)],capture_output=True,text=True,errors="replace",timeout=timeout)
        if exported.returncode:
            raise RuntimeError(f"Xyce schematic export failed: {exported.stderr}")
        lines = deck.read_text(encoding="utf-8").splitlines()
        # KiCad's ngspice exporter represents its SPICE reference node as GND.
        lines.insert(1, ".PREPROCESS REPLACEGROUND TRUE")
        deck.write_text("\n".join(lines)+"\n",encoding="utf-8")
    else:
        raise ValueError("Xyce needs a schematic or supplied testbench.")
    # Xyce uses its requested output basename for all .PRINT analyses.
    proc = worker_process.run([str(exe),"-o",str(work / "result"),str(deck)],cwd=cwd,
                          stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,errors="replace",timeout=timeout)
    (work / "console.txt").write_text(proc.stdout,encoding="utf-8")
    if proc.returncode or "End of Xyce(TM) Simulation" not in proc.stdout:
        raise ValueError("Xyce did not complete. See " + str(work / "console.txt"))
    tables = list(work.glob("result*.prn"))
    if len(tables) != 1:
        raise ValueError(f"Xyce requires one .PRINT table in standard PRN format, found {len(tables)}")
    rows = tables[0].read_text(encoding="utf-8").splitlines()
    headers = rows[0].split()
    numeric = [[float(x) for x in row.split()] for row in rows[1:] if row.strip() and not row.startswith("End")]
    if not numeric or not all(len(r)==len(headers) and all(map(math.isfinite,r)) for r in numeric):
        raise ValueError(f"Invalid Xyce table {tables[0]}")
    vectors = {name:[row[i] for row in numeric] for i,name in enumerate(headers)}
    axis = next((name for name in headers if name.upper() in {"FREQ","TIME","SWEEP"}),headers[0])
    sampled = sorted({round(i * (len(numeric)-1)/511) for i in range(512)})
    curves = Path(output) / "xyce-curves.json"
    traces = [{"name":name,"x":[vectors[axis][i] for i in sampled],"y":[values[i] for i in sampled]}
              for name,values in vectors.items() if name != axis and name.upper() != "INDEX"]
    curves.write_text(json.dumps(dict(x_label=axis,y_label="Native units",series=traces)),encoding="utf-8")
    stats = {name:dict(min=min(values),max=max(values)) for name,values in vectors.items()}
    violations = []
    for name,limits in config.get("limits",{}).items():
        if not limits or set(limits) - {"min","max"} or not all(math.isfinite(float(x)) for x in limits.values()):
            raise ValueError(f"Invalid Xyce limits for {name}")
        if (name not in stats or stats[name]["min"] < float(limits.get("min",-math.inf))
                or stats[name]["max"] > float(limits.get("max",math.inf))):
            violations.append(name)
    return dict(name="xyce",status="fail" if violations else "pass",detail=(
        f"Xyce completed {len(numeric)} samples." +
        (f" Failed limits: {', '.join(violations)}." if violations else "")),
        netlist=str(deck),curve_data=str(curves),table=str(tables[0]),vectors=stats)


def run_kipi(board, output, config, timeout):
    if config is None or config is False:
        return dict(name="kipi_dc", status="skipped", detail="No KiPI DC terminals supplied.")
    root, python = locations()
    source = Path(config.get("source", os.getenv("BOARDLAB_KIPI_SOURCE", root))).resolve()
    exe = Path(config.get("python", os.getenv("BOARDLAB_KIPI_PYTHON", python))).resolve()
    if not exe.is_file():
        raise FileNotFoundError(f"KiPI environment missing: {exe}")
    if not (source / "kipi" / "dc").is_dir():
        raise FileNotFoundError(f"KiPI source missing: {source}")
    if not board:
        raise ValueError("KiPI DC requires a board")
    output = Path(output).resolve()
    request = dict(config=config, board=str(Path(board).resolve()), source=str(source))
    result_path = output / "kipi-dc.json"
    proc = worker_process.run([str(exe), str(Path(__file__).resolve()), str(result_path)],
                          input=json.dumps(request), text=True, capture_output=True,
                          errors="replace", timeout=timeout, cwd=output)
    (output / "kipi-dc.log").write_text(proc.stdout + proc.stderr, encoding="utf-8")
    if proc.returncode:
        raise RuntimeError("KiPI DC solver: " + (proc.stderr or proc.stdout)[-1100:])
    return json.loads(result_path.read_text(encoding="utf-8"))


def solve(request):
    sys.path.insert(0,request["source"])
    from kipi.sources.kicad_pcb.reader import read_board
    from kipi.dc.pi.model import PISetup
    from kipi.dc.pi.tree import solve_tree

    config = request["config"]
    setup = PISetup.from_dict(config["setup"])
    snap = read_board(request["board"])
    if not setup.vrms or not setup.loads:
        raise ValueError("KiPI requires at least one VRM and one load")
    tree = solve_tree(snap, setup)
    loads = []
    violations = []
    failures = []
    if len(tree.loads) != len(setup.loads):
        failures.append("Missing requested loads")
    for terminal in tree.loads:
        known = math.isfinite(terminal.v_supply) and math.isfinite(terminal.drop)
        loads.append(dict(name=terminal.name, group=terminal.group,
                          current_a=terminal.current, supply_v=terminal.v_supply if known else None,
                          drop_v=terminal.drop if known else None, verdict=terminal.verdict))
        if not known or terminal.status:
            failures.append(f"{terminal.name}: {terminal.status or 'no finite result'}")
        if terminal.passed is False:
            violations.append(f"{terminal.name}: voltage outside tolerance")
        lim = config.get("max_drop_v", {}).get(terminal.name)
        if lim is not None:
            if not math.isfinite(float(lim)) or float(lim) < 0:
                raise ValueError("Invalid DC voltage drop limit")
            if known and terminal.drop_worst > float(lim):
                violations.append(f"{terminal.name}: worst-pin drop {terminal.drop_worst:g} V exceeds {lim:g} V")
    missing_limits = set(config.get("max_drop_v",{})) - {v.name for v in tree.loads}
    if missing_limits:
        failures.append(f"Missing constrained loads: {sorted(missing_limits)}")
    groups = {}
    if not tree.groups:
        failures.append("No copper mesh group solved")
    for name, group in tree.groups.items():
        summary = group.result.fields.summary
        groups[name] = dict(converged=bool(group.converged),
                            summary={k:float(v) for k,v in summary.items()
                                     if isinstance(v,(int,float)) and math.isfinite(v)})
        if not group.converged:
            failures.append(f"Group {name} did not converge")
    return dict(name="kipi_dc", status="error" if failures else "fail" if violations else "pass",
                detail=", ".join(failures+violations) or f"KiPI DC finite-element solve completed for {len(loads)} loads.",
                loads=loads, groups=groups, warnings=list(tree.warnings), board_assumptions=list(snap.assumed),
                engine="KiPI", source=request["source"])


if __name__ == "__main__":
    worker_process.isolate_windows_worker()
    result = solve(json.load(sys.stdin))
    Path(sys.argv[1]).write_text(json.dumps(result,indent=2,allow_nan=False),encoding="utf-8")
