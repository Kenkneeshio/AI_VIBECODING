"""Single-ended small-signal RF injection at a physical KiCad terminal."""
import json
import math
from pathlib import Path
import re
import worker_process
import sys

from sim_suite import _worker


def run_immunity(board_path, schematic, output, config, cli, timeout, progress=None):
    import pcbnew

    work=Path(output)/"rf-injection"
    work.mkdir()
    allowed={"source_pad","return_pad","monitor_pad","open_circuit_vrms","source_ohm",
             "series_inductance_h","coupling_f","max_monitor_vrms","start_hz","stop_hz","points"}
    extra=set(config)-allowed
    if extra: raise ValueError(f"Unknown RF injection settings: {sorted(extra)}")
    def number(key,default=None,allow_zero=False):
        value=float(config.get(key,default))
        if not math.isfinite(value) or value<0 or (value==0 and not allow_zero):
            raise ValueError(f"Invalid RF injection {key}")
        return value
    board=pcbnew.LoadBoard(str(board_path))
    pads={f.GetReference()+"."+p.GetNumber():p.GetNetname() for f in board.GetFootprints() for p in f.Pads()}
    def node(key):
        name=pads.get(config[key],"")
        if not re.fullmatch(r"[a-zA-Z0-9_./+\-]+",name):
            raise ValueError(f"Specify a connected {key} with a SPICE-compatible net name")
        return name
    source,ground,monitor=(node(k) for k in ("source_pad","return_pad","monitor_pad"))
    if ground.upper() not in ("0","GND") or ground.upper() in (source.upper(),monitor.upper()):
        raise ValueError("RF injection requires a ground return pad and non-ground signal terminals")
    volts=number("open_circuit_vrms")
    resistance=number("source_ohm")
    coupling=number("coupling_f")
    inductance=number("series_inductance_h",0,True)
    limit=number("max_monitor_vrms")
    start,stop=number("start_hz"),number("stop_hz")
    points=config.get("points",401)
    if type(points) is not int or not 2<=points<=512 or stop<=start:
        raise ValueError("Specify increasing frequencies and 2 to 512 linear samples per band")

    deck=work/"injection.cir"
    result=worker_process.run([str(cli),"sch","export","netlist","--format","spice","-o",str(deck),str(schematic)],
                          capture_output=True,text=True,errors="replace",timeout=timeout)
    if result.returncode: raise ValueError("Schematic export failed: "+result.stderr)
    original=deck.read_text(encoding="utf-8-sig")
    if re.search(r"(?im)^(?:[VI]\S*|\+)\s+[^\n]*\bAC\s+[\d.]",original):
        raise ValueError("The schematic has another AC drive; use a small-signal testbench with the RF source as its only AC stimulus")
    if "blrf_" in original.lower(): raise ValueError("BLRF_ fixture namespace already present in exported circuit")
    tokens={word.lower() for s in original.splitlines() if s and s[0].isalpha() for word in s.split()[1:]}
    if not {source.lower(),monitor.lower()}<=tokens:
        raise ValueError("The selected source and monitor nodes must both appear in the exported DUT circuit")
    fixture=["* BoardLab AC amplitudes use the RMS phasor convention",
             f"VBLRF_src blrf_src 0 DC 0 AC {volts:.12g}",
             f"RBLRF_src blrf_src blrf_c {resistance:.12g}"]
    target="blrf_l" if inductance else source
    fixture.append(f"CBLRF_couple blrf_c {target} {coupling:.12g}")
    if inductance: fixture.append(f"LBLRF_lead blrf_l {source} {inductance:.12g}")
    end=re.search(r"(?im)^\s*\.end\s*$",original)
    if end is None:raise ValueError("KiCad export missing .end")
    deck.write_text(original[:end.start()]+"\n"+"\n".join(fixture)+"\n.end\n",encoding="utf-8")
    request=dict(deck=str(deck),library=str(Path(cli).parent/"ngspice.dll"),analysis=f"ac lin {points} {start:.12g} {stop:.12g}",
                 cwd=str(Path(schematic).parent),folder=str(work),source="KiCad schematic with RF injection network",
                 vectors=[monitor.lower()])
    result=_worker("spice",request,work,sys.executable,timeout,progress)
    if result["status"]!="pass":raise ValueError(result["detail"])
    curves=json.loads((work/"spice-curves.json").read_text(encoding="utf-8"))
    signal=next((s for s in curves["series"] if s["name"]==monitor.lower()),None)
    if not signal or len(signal["y"])!=points:raise ValueError("Missing requested monitor or frequency samples")
    peak_index=max(range(points),key=signal["y"].__getitem__)
    peak=signal["y"][peak_index]
    frequency=signal["x"][peak_index]
    margin=limit-peak
    curves.update(y_label="Monitor voltage (V RMS)",series=[signal,dict(name="Design limit",x=[start,stop],y=[limit,limit])])
    (Path(output)/"immunity-curves.json").write_text(json.dumps(curves),encoding="utf-8")
    return dict(name="immunity",status="pass" if margin>=0 else "fail",
                detail=f"{monitor} reached {peak:.6g} V RMS at {frequency:.6g} Hz under {volts:g} V RMS open-circuit injection; limit {limit:g} V RMS.",
                peak_vrms=peak,worst_frequency_hz=frequency,margin_vrms=margin,fixture=config,source_net=source,
                monitor_net=monitor,deck=str(deck),points=points,
                scope="Linear single-ended pin-injection susceptibility on the schematic. The source impedance, coupling capacitor and optional lead inductance define the fixture. Excludes common-mode cable injection, modulation/demodulation, logic upset, ESD, EFT and surge.")
