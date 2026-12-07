"""Four-terminal ground shift from KiPI DC copper FEM and a declared broadband RL transfer."""
import json
import copy
import hashlib
import math
import os
from pathlib import Path
import shutil
import worker_process
import sys


def number(value, label, positive=False):
    val=float(value)
    if not math.isfinite(val) or (positive and val<=0):
        raise ValueError(f"Invalid {label}")
    return val


def dump(path, data):
    path.write_text(json.dumps(data,indent=2,allow_nan=False),encoding="utf-8")


def resolve_return_resistances(loop_cfg,ground_noise_result,board_path=None):
    """Resolve explicitly tagged local return resistances using this board's current terminals."""
    config=copy.deepcopy(loop_cfg)
    tagged=[b for b in config.get("branches",[]) if "resistance_from_ground_noise" in b]
    if not tagged:
        return config,[]
    if not ground_noise_result or ground_noise_result.get("status") not in ("pass","fail"):
        raise ValueError("A computed ground_noise check is required for extracted board-return resistances")
    dc=ground_noise_result["dc"]
    meshes=dc["meshes"]
    if len(meshes)!=2 or not dc.get("converged") or max(number(m["kcl_relative_error"],"relative KCL error") for m in meshes)>1e-5:
        raise ValueError("Ground-noise extraction did not meet the mesh and current-conservation checks")
    resistance=number(dc["driving_point_ohm"],"driving-point resistance",True)
    delta=abs(meshes[0]["driving_point_ohm"]-meshes[1]["driving_point_ohm"])
    if delta*dc["current_a"]*1000>dc["mesh_tolerance_mv"] or not math.isclose(meshes[1]["driving_point_ohm"],resistance):
        raise ValueError("Driving-point voltage drop did not converge within the mesh tolerance")
    digest=ground_noise_result.get("board_sha256")
    if board_path is not None and (not digest or digest!=hashlib.sha256(Path(board_path).read_bytes()).hexdigest()):
        raise ValueError("Ground-noise result was calculated from another PCB revision")
    nodes={n["id"]:n for n in config["nodes"]}
    if len(nodes)!=len(config["nodes"]):
        raise ValueError("Ambiguous ground-loop node identifiers")
    terminals=set(dc["pads"][:2])
    evidence=[]
    for branch in tagged:
        if branch.pop("resistance_from_ground_noise") is not True or branch["kind"]!="board_return" or "resistance_ohm" in branch:
            raise ValueError("An extracted board_return needs resistance_from_ground_noise=true in place of resistance_ohm")
        ends=[nodes[branch[k]] for k in ("from","to")]
        if {n.get("pad") for n in ends}!=terminals or any(n.get("net")!=dc["net"] for n in ends):
            raise ValueError(f"{branch['id']}: extracted board return must use the ground_noise current pads and net")
        branch["resistance_ohm"]=resistance
        evidence.append(dict(branch=branch["id"],net=dc["net"],pads=[n["pad"] for n in ends],resistance_ohm=resistance,
                             coarse_fine_delta_ohm=delta,board_sha256=digest,source="KiPI driving-point copper resistance"))
    return config,evidence


def extract(board,config):
    from kipi.core.mesh.mesher import mesh_net
    from kipi.dc.solver.fem import solve
    from kipi.dc.solver.setup import CurrentLoad,NetProblem,SolveSettings,VoltageSource
    from kipi.sources.kicad_pcb.reader import read_board

    snap=read_board(str(board))
    if not snap.stackup.from_board or not snap.stackup.copper or any(c.thickness_mm<=0 for c in snap.stackup.copper):
        raise ValueError("Ground resistance requires saved KiCad copper thicknesses")
    net=config["net"]
    if any(z.net==net and not any(z.filled.values()) for z in snap.zones):
        raise ValueError("Refill and save all zones on the selected net before ground extraction")
    names=[config[key] for key in ("source_pad","sink_pad","probe_plus","probe_minus")]
    if len(set(names))!=4:
        raise ValueError("Four distinct physical current and voltage pads are required")
    pads=[]
    for label in names:
        found=[p for p in snap.pads if p.label==label and p.net==net]
        if len(found)!=1:
            raise ValueError(f"Expected one pad named {label} on {net}; found {len(found)}")
        pads.append(found[0])
    ids=[p.id for p in pads]
    current=number(config["dc_current_a"],"DC current",True)
    pitches=[number(x,"mesh edge",True) for x in config.get("mesh_edge_mm",[.6,.3])]
    if len(pitches)!=2 or pitches[0]<=pitches[1]:
        raise ValueError("mesh_edge_mm needs coarse then fine positive sizes")
    meshes=[]
    for pitch in pitches:
        settings=SolveSettings(max_edge_mm=pitch)
        if "via_plating_um" in config:
            plating=number(config["via_plating_um"],"via plating",True)/1000
            for rule in settings.via_rules:
                rule.plating_mm=plating
        # Contact surfaces are equipotential. Both sense terminals draw zero current.
        problem=NetProblem(net,sources=[VoltageSource("reference",[ids[1]],0.)],
                           loads=[CurrentLoad("injection",[ids[0]],-current),
                                  CurrentLoad("sense_plus",[ids[2]],0),CurrentLoad("sense_minus",[ids[3]],0)],
                           settings=settings)
        mesh=mesh_net(snap,net,ids,max_edge_mm=pitch,circle_quad_segs=settings.circle_quad_segs)
        result=solve(snap,mesh,problem)
        voltages={}
        for pad in pads:
            nodes=next(iter(mesh.pad_nodes[pad.id].values()))
            voltages[pad.label]=number(result.node_v[nodes[0]],pad.label)
        kcl=abs(result.source_current["reference"]+current)/current
        if kcl>1e-5 or result.dead_pads:
            raise ValueError("DC terminal current balance or connectivity failed")
        delta=voltages[names[2]]-voltages[names[3]]
        drive_drop=voltages[names[0]]-voltages[names[1]]
        meshes.append(dict(max_edge_mm=pitch,triangles=len(mesh.tris),nodes=len(mesh.points),
                           voltages_v=voltages,transfer_ohm=delta/current,shift_mv=delta*1000,
                           driving_point_ohm=drive_drop/current,drive_drop_mv=drive_drop*1000,
                           kcl_relative_error=kcl,warnings=result.warnings))
    return dict(net=net,pads=names,current_a=current,meshes=meshes,
                copper_mm={c.name:c.thickness_mm for c in snap.stackup.copper},
                model="KiPI DC sheet and via-barrel FEM, copper at 20 °C. High-impedance sense contacts on the same net.",
                board_assumptions=snap.assumed)


def sweep(work,config,dc,executable):
    model=config["bounce"]
    provenance=model["model_source"]
    if not isinstance(provenance,str) or not provenance.strip():
        raise ValueError("Document the source and orientation of the transfer inductance in bounce.model_source")
    inductance=number(model["inductance_h"],"signed fixture transfer inductance")
    upper=number(model["valid_through_hz"],"highest model frequency",True)
    points=[(number(row["hz"],"frequency",True),number(row["current_rms_a"],"RMS current",True),
             number(row["limit_mv"],"ground noise limit in mV",True)) for row in model["lines"]]
    if not 1<=len(points)<=512 or len({f for f,_,_ in points})!=len(points) or max(f for f,_,_ in points)>upper:
        raise ValueError("Provide 1–512 distinct tones inside the declared RL model frequency range")
    points.sort()
    resistances=[number(model.get("resistance_ohm",m["transfer_ohm"]),"four-terminal resistance") for m in dc["meshes"]]
    deck=["BoardLab signed four-terminal noise transfer","Iharm 0 src AC 1","Vsense src 0 0"]
    for i,r in enumerate(resistances):
        out=f"probe{i}"
        ohmic=f"rnode{i}" if inductance else out
        deck.append(f"Hr{i} {ohmic} 0 Vsense {r:.17g}")
        if inductance:
            deck.extend([f"Fi{i} {ohmic} {out} Vsense {math.copysign(1,inductance):.0f}",
                         f"Lx{i} {out} {ohmic} {abs(inductance):.17g}"])
    deck+=[".control","set noaskquit","set wr_singlescale","set numdgt=15"]
    for i,(freq,_,_) in enumerate(points):
        deck.extend([f"ac lin 1 {freq:.17g} {freq:.17g}",
                     f"wrdata tone-{i}.dat real(v(probe0)) imag(v(probe0)) real(v(probe1)) imag(v(probe1))"])
    deck+=["quit",".endc",".end"]
    (work/"fixture.cir").write_text("\n".join(deck)+"\n",encoding="ascii")
    proc=worker_process.run([str(executable),"-b","-o","ngspice.log","fixture.cir"],cwd=work,capture_output=True,timeout=120)
    if proc.returncode or not (work/"ngspice.log").is_file():
        raise RuntimeError("ngspice ground-bounce AC solve failed")
    log=(work/"ngspice.log").read_text(errors="replace").lower()
    if any(s in log for s in ("fatal error","error:","analysis aborted")):
        raise RuntimeError("ngspice failed; see ground-noise/ngspice.log")
    rows=[]
    for i,(freq,amps,limit) in enumerate(points):
        data=[number(x,"ngspice output") for x in (work/f"tone-{i}.dat").read_text().split()]
        if len(data)!=5 or not math.isclose(data[0],freq,rel_tol=1e-8):
            raise ValueError("ngspice returned an unexpected transfer table")
        z=[complex(*data[1:3]),complex(*data[3:5])]
        mv=[abs(v)*amps*1000 for v in z]
        worst=max(mv)
        rows.append(dict(hz=freq,current_rms_a=amps,transfer_real_ohm=z[1].real,transfer_imag_ohm=z[1].imag,
                         transfer_abs_ohm=abs(z[1]),noise_mv_rms=mv[1],coarse_mv_rms=mv[0],limit_mv=limit,
                         noise_dbuv=20*math.log10(mv[1]*1000) if mv[1] else None,
                         worst_margin_db=20*math.log10(limit/worst) if worst else None,pass_both=worst<=limit))
    return dict(lines=rows,model_source=provenance,inductance_h=inductance,valid_through_hz=upper,
                transfer_resistance_ohm=resistances[-1],
                resistance_source="Declared transfer resistance" if "resistance_ohm" in model else "KiPI four-terminal DC extraction",
                model="One-way Ztransfer(f) = Rtransfer + jωLtransfer for the declared source/probe orientation and valid band.")


def run_ground_noise(board_path,output_dir,config,on_progress=None):
    from emi_suite import electrical_runtime

    if not config:
        return dict(name="ground_noise",status="skipped",detail="No ground-noise fixture selected.")
    try:
        allowed={"net","source_pad","sink_pad","probe_plus","probe_minus","dc_current_a","max_dc_mv",
                 "mesh_edge_mm","mesh_tolerance_mv","via_plating_um","bounce","ngspice","source","python","timeout_s"}
        unknown=set(config)-allowed
        if unknown:
            raise ValueError(f"Unsupported ground-noise options: {sorted(unknown)}")
        unknown=set(config["bounce"])-{"model_source","valid_through_hz","inductance_h","resistance_ohm","lines"}
        if unknown:
            raise ValueError(f"Unsupported bounce model options: {sorted(unknown)}")
        work=Path(output_dir).resolve()/"ground-noise"
        work.mkdir(parents=True,exist_ok=False)
        base=electrical_runtime()
        kipi=base.parent/"extra/KiPI"
        source=Path(config.get("source") or os.getenv("BOARDLAB_KIPI_SOURCE") or kipi/"source/KiPI-HEAD").resolve()
        python=Path(config.get("python") or os.getenv("BOARDLAB_KIPI_PYTHON") or kipi/"env/Scripts/python.exe").resolve()
        if on_progress:
            on_progress("ground_noise","Meshing ground copper and solving two four-terminal DC meshes")
        board_path=Path(board_path).resolve(strict=True)
        digest=hashlib.sha256(board_path.read_bytes()).hexdigest()
        request=dict(board=str(board_path),config=config,source=str(source))
        proc=worker_process.run([str(python),str(Path(__file__).resolve()),str(work/"dc.json")],cwd=work,input=json.dumps(request),
                            capture_output=True,text=True,errors="replace",timeout=config.get("timeout_s",600))
        (work/"kipi.log").write_text(proc.stdout+proc.stderr,encoding="utf-8")
        if proc.returncode:
            raise RuntimeError((proc.stderr or proc.stdout)[-850:])
        dc=json.loads((work/"dc.json").read_text(encoding="utf-8"))
        delta=abs(dc["meshes"][0]["shift_mv"]-dc["meshes"][1]["shift_mv"])
        tol=number(config.get("mesh_tolerance_mv",.02),"mesh comparison in mV",True)
        limit=number(config["max_dc_mv"],"DC shift limit",True)
        dc.update(limit_mv=limit,mesh_delta_mv=delta,mesh_tolerance_mv=tol,
                  driving_point_ohm=dc["meshes"][-1]["driving_point_ohm"],transfer_ohm=dc["meshes"][-1]["transfer_ohm"],
                  converged=delta<=tol,pass_both=all(abs(m["shift_mv"])<=limit for m in dc["meshes"]))
        if on_progress:
            on_progress("ground_noise","Solving ngspice harmonic transfer impedance")
        exe=config.get("ngspice") or shutil.which("ngspice") or base/"Qucs-S/bin/ngspice_con.exe"
        bounce=sweep(work,config,dc,exe)
        passed=dc["converged"] and dc["pass_both"] and all(r["pass_both"] for r in bounce["lines"])
        if hashlib.sha256(board_path.read_bytes()).hexdigest()!=digest:
            raise ValueError("PCB changed during ground-noise analysis")
        report=dict(name="ground_noise",status="pass" if passed else "fail",board=str(board_path),board_sha256=digest,dc=dc,bounce=bounce,
                    detail=f"Ground shift {dc['meshes'][-1]['shift_mv']:.6g} mV DC; maximum sampled AC noise {max(row['noise_mv_rms'] for row in bounce['lines']):.6g} mV RMS.",
                    unassessed=["Separate ground nets or physical bonds, mutual coupling to unrelated circuits, skin/proximity effects, resonances and unlisted noise tones."])
        if not dc["converged"]:
            report["detail"]+=" The two DC mesh shifts disagree beyond tolerance."
        if not dc["pass_both"]:
            report["detail"]+=" The DC shift exceeds its limit."
        above=[row["hz"] for row in bounce["lines"] if not row["pass_both"]]
        if above:
            report["detail"]+=" AC RMS limit exceeded at "+", ".join(f"{hz:g} Hz" for hz in above)+"."
        curve=work.parent/"ground-noise-curves.json"
        dump(curve,dict(x_label="Frequency (Hz)",y_label="Noise (mV RMS)",series=[
            dict(name=label,x=[r["hz"] for r in bounce["lines"]],y=[r[key] for r in bounce["lines"]])
            for label,key in [("Noise","noise_mv_rms"),("Limit","limit_mv")]]))
        report["curve_data"]=str(curve)
        dump(work/"result.json",report)
        return report
    except Exception as exc:
        return dict(name="ground_noise",status="error",detail=f"Ground-noise assessment unavailable: {exc}")


if __name__=="__main__":
    worker_process.isolate_windows_worker()
    args=json.load(sys.stdin)
    sys.path.insert(0,args["source"])
    dump(Path(sys.argv[1]),extract(args["board"],args["config"]))
