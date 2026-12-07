"""Simulate a symmetric two-trace microstrip section with atlc and ngspice."""
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import worker_process
import tempfile

import pcbnew as pcb

from emi_suite import electrical_runtime
from impedance_suite import _atlc, _field, _lanes, _point, _positive, _section, _stackup
import route_board


C0=299792458.


def _parameters(config):
    defaults=dict(drive_v=1.,rise_time_ps=100.,source_ohm=50.,load_ohm=50.,victim_near_ohm=50.,
                  victim_far_ohm=50.,max_next_mv=50.,max_fext_mv=30.,max_mesh_delta_mv=5.,launch_mm=1.5)
    allowed=set(defaults)|{"aggressor","victim","source_pad","ground_net","reference_layer","atlc","ngspice"}
    if not isinstance(config,dict) or set(config)-allowed:
        raise ValueError(f"Expected crosstalk settings from {sorted(allowed)}")
    names=[config.get("aggressor"),config.get("victim")]
    if not all(isinstance(n,str) and n for n in names) or names[0]==names[1] or config.get("ground_net","GND") in names:
        raise ValueError("Specify distinct aggressor, victim and reference nets")
    if "source_pad" in config and not isinstance(config["source_pad"],str):
        raise ValueError("source_pad must identify an aggressor pad as reference.number")
    return names,{key:_positive(config.get(key,default),key) for key,default in defaults.items()}


def _modes(field,length):
    modes={}
    for mode in ("even","odd"):
        def read(label):
            match=re.search(rf"\b{re.escape(label)}=\s*([\d.eE+-]+)",field["console"])
            if not match:
                raise ValueError(f"atlc omitted {label}")
            return _positive(float(match[1]),label)
        er=read("Er_"+mode)
        z=read("Z"+mode)
        modes[mode]=dict(impedance_ohm=z,effective_permittivity=er,
                         delay_s=length*1e-3*math.sqrt(er)/C0)
    return modes


def _ports(board,names,section,source):
    axes,lanes=_lanes(board,{"nets":names})
    pads=route_board.by_net(board)
    ends={}
    for i,lane in enumerate(lanes):
        name=lane[0]
        ordered=sorted(pads[name],key=lambda p:axes.local(_point(p.GetPosition())))
        ends[name]=[dict(anchor=p.GetParentFootprint().GetReference()+"."+p.GetNumber(),
                         anchor_xy_mm=_point(p.GetPosition()),section_xy_mm=section["uniform_centerlines_xy_mm"][i][k])
                    for k,p in enumerate(ordered)]
    if source is None:
        source=ends[names[0]][0]["anchor"]
    anchors=[p["anchor"] for p in ends[names[0]]]
    if source not in anchors:
        raise ValueError(f"source_pad must name one of the aggressor terminals {anchors}")
    near=anchors.index(source)
    return {name:dict(near=ends[name][near],far=ends[name][1-near]) for name in names}


def _transient(executable,work,modes,p):
    """Power-consistent even/odd modal ports, using per-conductor atlc Zodd/Zeven."""
    work.mkdir(parents=True,exist_ok=True)
    delays=[v["delay_s"] for v in modes.values()]
    rise=p["rise_time_ps"]*1e-12
    start=min(delays)
    end=start+2*rise+12*max(delays)
    step=min(rise/50,min(delays)/40)
    if end/step>60000:
        raise ValueError("Rise time and propagation delay require more than 60000 transient steps")
    lines=["BoardLab two independent quiet/driven microstrips",
           f"Vsrc src 0 PWL(0 0 {start:.16g} 0 {start+rise:.16g} {p['drive_v']:.16g} {end:.16g} {p['drive_v']:.16g})",
           f"Rsource src an {p['source_ohm']}",f"Rload af 0 {p['load_ohm']}",
           f"Rnear vn 0 {p['victim_near_ohm']}",f"Rfar vf 0 {p['victim_far_ohm']}"]
    for side in ("n","f"):
        for letter,sign in (("e","+"),("o","-")):
            port=letter+side
            # Ve=(Va+Vv)/2, Vo=(Va-Vv)/2; Ia=Ie+Io, Iv=Ie-Io.
            lines.extend([f"Bm{port} d{port} 0 V=(V(a{side}){sign}V(v{side}))/2",
                          f"Vs{port} d{port} {port} 0",
                          f"Fa{port} a{side} 0 Vs{port} 1",
                          f"Fv{port} v{side} 0 Vs{port} {1 if letter=='e' else -1}"])
    for label,letter in (("even","e"),("odd","o")):
        m=modes[label]
        lines.append(f"T{letter} {letter}n 0 {letter}f 0 Z0={m['impedance_ohm']:.16g} TD={m['delay_s']:.16g}")
    lines.extend([".control","set noaskquit","set wr_singlescale","set numdgt=15",
                  f"tran {step:.16g} {end:.16g} 0 {step:.16g}","wrdata waveform.dat v(an) v(af) v(vn) v(vf)",
                  "quit",".endc",".end"])
    with tempfile.TemporaryDirectory(dir=work) as scratch:
        tmp=Path(scratch)
        (tmp/"fixture.cir").write_text("\n".join(lines)+"\n",encoding="ascii")
        run=worker_process.run([str(executable),"-b","-o","ngspice.log","fixture.cir"],cwd=tmp,
                           timeout=120,capture_output=True,text=True,errors="replace")
        for name in ("fixture.cir","ngspice.log","waveform.dat"):
            if (tmp/name).is_file():
                shutil.copy2(tmp/name,work/name)
        if run.returncode or not (tmp/"waveform.dat").is_file():
            raise RuntimeError("ngspice failed to complete the transient. Inspect ngspice.log")
        rows=[list(map(float,line.split())) for line in (tmp/"waveform.dat").read_text().splitlines() if line.strip()]
    if (len(rows)<3 or any(len(row)!=5 or not all(map(math.isfinite,row)) for row in rows)
            or rows[-1][0]<end*.999 or any(b[0]<=a[0] for a,b in zip(rows,rows[1:]))):
        raise ValueError("Incomplete or invalid ngspice transient")
    result={}
    for name,column in (("next",3),("fext",4)):
        peak=max(rows,key=lambda row:abs(row[column]))
        volts=abs(peak[column])
        result[name]=dict(peak_mv=1000*volts,signed_peak_mv=1000*peak[column],time_ps=1e12*peak[0],
                          db_re_source_step=20*math.log10(volts/p["drive_v"]) if volts>0 else None)
    result.update(samples=len(rows),step_ps=step*1e12,observation_ps=end*1e12,
                  aggressor_final_v=rows[-1][2],aggressor_far_peak_v=max(abs(row[2]) for row in rows))
    return result


def _curves(raw,output,victim,ports):
    rows=[tuple(map(float,s.split())) for s in raw.read_text().splitlines() if s.strip()]
    # Keep extrema of both victim channels when the raw transient is large.
    stride=max(1,math.ceil(len(rows)/350))
    keep={0,len(rows)-1}
    for start in range(0,len(rows),stride):
        indices=range(start,min(start+stride,len(rows)))
        for column in (3,4):
            keep.add(min(indices,key=lambda i:rows[i][column]))
            keep.add(max(indices,key=lambda i:rows[i][column]))
    chosen=[rows[i] for i in sorted(keep)]
    time=[round(r[0]*1e12,7) for r in chosen]
    series=[dict(name=f"{victim} {side} · {ports[victim][side]['anchor']}",x=time,
                 y=[round(r[col]*1e3,9) for r in chosen]) for side,col in (("near",3),("far",4))]
    (output/"crosstalk-curves.json").write_text(json.dumps(dict(x_label="Time (ps)",y_label="Victim voltage (mV)",
                                                             series=series),allow_nan=False)+"\n",encoding="utf-8")


def analyze_crosstalk(board, output_dir, config, on_progress=None):
    output=Path(output_dir).resolve()
    output.mkdir(parents=True,exist_ok=True)
    try:
        path=Path(board).resolve(strict=True)
        names,params=_parameters(config)
        stack=_stackup(path,config)
        native=pcb.LoadBoard(str(path))
        native.BuildConnectivity()
        section=_section(native,stack,{"nets":names},params["launch_mm"])
        ports=_ports(native,names,section,config.get("source_pad"))
        solver=_atlc(config)
        spice=Path(config.get("ngspice") or os.environ.get("BOARDLAB_NGSPICE") or shutil.which("ngspice")
                   or electrical_runtime()/"Qucs-S/bin/ngspice_con.exe").resolve(strict=True)
        results={}
        for stage in ("check","refined"):
            if on_progress:
                on_progress("Solving coupled trace fields",f"{names[0]} → {names[1]} · {stage} mesh")
            field=_field(solver,stack,section["width_mm"],section["gap_mm"],stage)
            modes=_modes(field,section["uniform_length_mm"])
            if on_progress:
                on_progress("Simulating crosstalk",f"{params['rise_time_ps']:g} ps driven edge · {stage} mesh")
            response=_transient(spice,output/"crosstalk"/stage,modes,params)
            results[stage]=dict(modes=modes,field=field,transient=response)
        checks={}
        for key in ("next","fext"):
            refined=results["refined"]["transient"][key]
            delta=abs(refined["peak_mv"]-results["check"]["transient"][key]["peak_mv"])
            limit=params["max_"+key+"_mv"]
            margin=limit-refined["peak_mv"]-delta
            checks[key]=dict(**refined,mesh_delta_mv=delta,limit_mv=limit,guarded_margin_mv=margin,
                             status="pass" if margin>=0 and delta<=params["max_mesh_delta_mv"] else "fail")
        passed=all(r["status"]=="pass" for r in checks.values())
        _curves(output/"crosstalk/refined/waveform.dat",output,names[1],ports)
        result=dict(name="crosstalk",status="pass" if passed else "fail",aggressor=names[0],victim=names[1],
                    detail=f"NEXT {checks['next']['peak_mv']:.3f} mV, FEXT {checks['fext']['peak_mv']:.3f} mV",
                    section=section,stackup=stack,ports=ports,bench=params,checks=checks,meshes=results,
                    artifacts=dict(curves="crosstalk-curves.json",refined_waveform="crosstalk/refined/waveform.dat",
                                   refined_netlist="crosstalk/refined/fixture.cir",check_waveform="crosstalk/check/waveform.dat"),
                    solvers={"atlc":str(solver),"ngspice":str(spice)},
                    scope="Isolated uniform two-conductor section with symmetric cross-section, ideal conductors, resistive external terminations and a single linear voltage edge. Ports at the section boundaries exclude pad launches and fan-in. Peaks include reflections over the recorded transient.")
    except (ValueError,OSError,KeyError,IndexError,TypeError,RuntimeError,subprocess.SubprocessError) as e:
        (output/"crosstalk-curves.json").unlink(missing_ok=True)
        result=dict(name="crosstalk",status="error",detail=str(e))
    (output/"crosstalk.json").write_text(json.dumps(result,indent=2,allow_nan=False)+"\n",encoding="utf-8")
    return result
