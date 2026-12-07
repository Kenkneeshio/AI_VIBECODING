"""BoardLab finite-board FDTD emission model with openEMS NF2FF and feed-current normalization."""
import json
import math
import os
from pathlib import Path
import re
import subprocess
import worker_process
import sys
import time


def _geometry(path, config):
    import pcbnew as k

    b=k.LoadBoard(str(path))
    h=float(config["height_mm"])
    src,ref=config["net"],config["reference_net"]
    bottom=b.GetLayerID(config["reference_layer"])
    outline=k.SHAPE_POLY_SET()
    if not b.GetBoardPolygonOutlines(outline) or outline.OutlineCount()!=1:
        raise ValueError("NF2FF needs a single closed substrate outline")
    bounds=b.GetBoardEdgesBoundingBox()
    center=bounds.GetCenter()
    xy=lambda p:[k.ToMM(p.x-center.x),k.ToMM(center.y-p.y)]
    def polygons(poly):
        value=[]
        for ix in range(poly.OutlineCount()):
            if poly.HoleCount(ix):
                raise ValueError("NF2FF does not support holes in the selected dielectric/copper polygons")
            line=poly.COutline(ix)
            value.append([xy(line.CPoint(i)) for i in range(line.PointCount())])
        return value
    def shapes(item,layer):
        p=k.SHAPE_POLY_SET()
        item.TransformShapeToPolygon(p,layer,0,10000,k.ERROR_INSIDE)
        return polygons(p)
    signal=[]
    ground=[]
    pads={}
    for t in b.GetTracks():
        if t.GetClass() not in ("PCB_TRACK","PCB_ARC"):
            continue
        if t.GetLayer()==k.F_Cu and t.GetNetname()==src:
            signal+=shapes(t,k.F_Cu)
        if t.GetLayer()==bottom and t.GetNetname()==ref:
            ground+=shapes(t,bottom)
    for z in b.Zones():
        if z.GetNetname()==ref and z.HasFilledPolysForLayer(bottom):
            ground+=polygons(z.GetFilledPolysList(bottom))
    for fp in b.GetFootprints():
        for pad in fp.Pads():
            if pad.GetNetname()==src and pad.IsOnLayer(k.F_Cu):
                if pad.GetAttribute()==k.PAD_ATTRIB_PTH:
                    raise ValueError("NF2FF feed and termination currently require surface pads")
                signal+=shapes(pad,k.F_Cu)
                pads[f"{fp.GetReference()}.{pad.GetNumber()}"]=xy(pad.GetPosition())
    if not ground or not signal:
        raise ValueError("Missing finite reference or signal copper")
    return dict(substrate=polygons(outline)[0],signal=signal,ground=ground,height_mm=h,
                epsilon_r=float(config.get("epsilon_r",4.2)),drive=pads[config["from_pad"]],
                load=pads[config["to_pad"]],origin_kicad_mm=[k.ToMM(center.x),k.ToMM(center.y)])


def run_nf2ff(work,board_path,path_config,spec,lines,current_progress=None):
    from emi_suite import electrical_runtime

    base=electrical_runtime()
    runtime=Path(spec.get("openems_dir",base/"openEMS/openEMS")).resolve()
    python=Path(spec.get("python",base/"ems-env/Scripts/python.exe")).resolve()
    env=dict(os.environ,OPENEMS_INSTALL_PATH=str(runtime),OMP_NUM_THREADS="2",OPENBLAS_NUM_THREADS="1",
             PATH=os.pathsep.join([str(runtime),os.environ["PATH"]]))
    geo=_geometry(board_path,path_config)
    (work/"finite-board.json").write_text(json.dumps(geo),encoding="utf-8")
    options=dict(lines=lines,spec=spec,geometry=geo)
    freqs=[l[0] for l in lines]
    xs,ys=zip(*geo["substrate"])
    extent=math.hypot(max(xs)-min(xs),max(ys)-min(ys))*1e-3
    min_distance=max(2*extent*extent*max(freqs)/299792458.,299792458./min(freqs))
    if not float(spec["distance_m"]) >= min_distance:
        raise ValueError(f"NF2FF receiver must be in the far zone, at least {min_distance:.3g} m for this model")
    steps=spec.get("mesh_mm",[2.0,1.2])
    if len(steps)!=2 or not 0<float(steps[1])<float(steps[0]):
        raise ValueError("mesh_mm must supply coarse and fine lateral spacings in decreasing order")
    if type(spec.get("max_steps",70000)) is not int or spec.get("max_steps",70000)<100:
        raise ValueError("max_steps must be an integer >=100")
    tol=float(spec.get("mesh_tolerance_db",3.0))
    if not .0<tol<=20:
        raise ValueError("mesh_tolerance_db must be in (0,20]")
    solves=[]
    for idx,pitch in enumerate(steps):
        label=("coarse","fine")[idx]
        folder=work/f"nf2ff-{label}"
        folder.mkdir()
        (folder/"request.json").write_text(json.dumps(dict(**options,pitch=float(pitch),mesh_index=idx)),encoding="utf-8")
        log=folder/"openems.log"
        if current_progress:
            current_progress("emi",f"Running {label} openEMS NF2FF mesh ({pitch} mm)")
        end=time.monotonic()+float(spec.get("timeout_s",900))
        with log.open("wb") as out:
            proc=worker_process.popen([str(python),str(Path(__file__).resolve()),str(folder)],cwd=folder,
                                  stdout=out,stderr=subprocess.STDOUT,env=env)
            offset=0
            try:
                while proc.poll() is None:
                    if time.monotonic()>=end:
                        raise TimeoutError(f"NF2FF {label} mesh exceeded configured time")
                    if current_progress:
                        with log.open("rb") as stream:
                            stream.seek(offset)
                            for raw in stream:
                                if not raw.endswith(b"\n"):
                                    break
                                offset=stream.tell()
                                msg=raw.decode(errors="replace").strip()
                                if "Timestep:" in msg or "simulation size" in msg:
                                    current_progress("emi",f"{label}: {msg}")
                    time.sleep(.3)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
        if proc.returncode:
            raise RuntimeError(f"NF2FF {label} failed: "+log.read_text(errors="replace")[-850:])
        text=log.read_text(errors="replace")
        res=json.loads((folder/"fields.json").read_text(encoding="utf-8"))
        res.update(_solver_stats(text))
        res["log"]=str(log)
        solves.append(res)
    delta=[abs(a["dbuv_m"]-b["dbuv_m"]) for a,b in zip(solves[0]["lines"],solves[1]["lines"])]
    return dict(engine="openEMS FDTD + NF2FF",lines=solves[1]["lines"],meshes=solves,
                mesh_comparison_db=delta,mesh_tolerance_db=tol,
                converged=all(s["energy_converged"] for s in solves) and max(delta)<=tol,
                model_file=str(work/"finite-board.json"),drive_pad=path_config["from_pad"],
                termination_pad=path_config["to_pad"],distance_m=float(spec["distance_m"]),
                scope="Selected top net and surface pads, finite reference copper and substrate down to that reference. Deeper layers, coatings, other nets, enclosure, cabling and connector launches omitted.",
                detector="RMS field per spectral line, scaled by simulated source-port current magnitude",
                normalization="E_norm at requested radius divided by |IF_tot| from the driven port, multiplied by the supplied RMS harmonic current.",
                angle_step_deg=float(spec.get("angle_step_deg",10)),
                polarization="Total field magnitude, sampled full sphere (theta 0–180, phi 0–360).")


def _solver_stats(log):
    """Read the exact energy criterion reported by openEMS with exact_endcriteria."""
    stats={"energy_converged":False}
    mesh=re.search(r"-->\s*(\d+) FDTD cells",log)
    if mesh:
        stats["cells"]=int(mesh[1])
    decay=re.search(r"end-criteria of\s*(-?[\d.]+)dB reached after\s+(\d+) timesteps\s+\((-?[\d.]+)dB\)",log,re.I)
    if decay:
        stats.update(energy_converged=True,timesteps=int(decay[2]),residual_db=float(decay[3]))
    return stats


def _field_line(hz, current_rms_a, limit_dbuv_m, port_current_abs, far_field_abs, theta_deg, phi_deg):
    """Normalize one openEMS spectral far field to the requested terminal RMS current."""
    if not math.isfinite(port_current_abs) or port_current_abs<=1e-18:
        raise ValueError(f"Source current too small to normalize at {hz:g} Hz")
    factor=far_field_abs/port_current_abs
    if not math.isfinite(factor) or factor<=0:
        raise ValueError("Invalid normalized far field")
    field=factor*current_rms_a
    level=20*math.log10(field*1e6)
    return dict(hz=hz,current_rms_a=current_rms_a,e_rms_v_m=field,dbuv_m=level,limit_dbuv_m=limit_dbuv_m,
                margin_db=limit_dbuv_m-level,theta_deg=theta_deg,phi_deg=phi_deg,
                simulated_far_field_abs=far_field_abs,simulated_port_current_abs=port_current_abs,
                transfer_v_per_m_per_a=factor)


def solve(folder):
    import numpy as np
    from CSXCAD import ContinuousStructure
    from openEMS import openEMS

    req=json.loads((folder/"request.json").read_text())
    geo,spec=req["geometry"],req["spec"]
    lines=req["lines"]
    f=np.asarray([s[0] for s in lines])
    f0=(max(f)+min(f))/2
    fc=max((max(f)-min(f))/2,f0*.45)
    criterion=float(spec.get("energy_db",-45))
    if not -120<=criterion<=-30:
        raise ValueError("energy_db must be between -120 and -30 dB")
    fdtd=openEMS(NrTS=spec.get("max_steps",70000),EndCriteria=10**(criterion/10))
    fdtd.SetGaussExcite(f0,fc)
    fdtd.SetBoundaryCond(["PML_8"]*6)
    cs=ContinuousStructure()
    fdtd.SetCSX(cs)
    mesh=cs.GetGrid()
    mesh.SetDeltaUnit(.001)
    h=geo["height_mm"]
    sub=np.asarray(geo["substrate"]).T
    dielectric=cs.AddMaterial("Substrate",epsilon=geo["epsilon_r"])
    loss=float(spec.get("loss_tangent",.015))
    if not 0<=loss<1:
        raise ValueError("loss_tangent must be in [0,1)")
    # Constant conductivity gives the requested dissipation factor at pulse center.
    dielectric.SetMaterialProperty(kappa=2*math.pi*f0*8.8541878128e-12*geo["epsilon_r"]*loss)
    dielectric.AddLinPoly(points=sub,norm_dir="z",elevation=0,length=h,priority=1)
    for key,z in [("signal",h),("ground",0)]:
        metal=cs.AddMetal(key)
        for poly in geo[key]:
            metal.AddPolygon(points=np.array(poly).T,norm_dir="z",elevation=z,priority=5)
    drive=geo["drive"]
    load=geo["load"]
    feed_r=float(spec.get("source_ohm",50))
    load_r=float(spec.get("termination_ohm",50))
    if min(feed_r,load_r)<=0 or not all(map(math.isfinite,[feed_r,load_r])):
        raise ValueError("Supply positive source and load impedances")
    port=fdtd.AddLumpedPort(1,feed_r,[*drive,0],[*drive,h],"z",1,priority=10)
    fdtd.AddLumpedPort(2,load_r,[*load,0],[*load,h],"z",0,priority=10)
    pitch=req["pitch"]
    # Retain conductor width, pad extents and terminal axes. Avoid tiny cells
    # from unrelated polygon rounding just beyond another polygon edge.
    gap=max(.025,min(.14,pitch*.08))
    air_pitch=299792458./(f0+fc)*1000/18
    pad_air=max(air_pitch*3,14)
    for axis,key in enumerate("xy"):
        low,high=min(sub[axis]),max(sub[axis])
        anchors={low,high,drive[axis],load[axis]}
        for poly in geo["signal"]:
            vals=np.asarray(poly)[:,axis]
            anchors.update([float(np.min(vals)),float(np.max(vals))])
        gridlines=sorted(anchors)
        axis_lines=[gridlines[0]]
        for line in gridlines[1:]:
            if line-axis_lines[-1]>=gap:
                axis_lines.append(line)
        dense=[]
        for a,b in zip(axis_lines,axis_lines[1:]):
            dense.extend(np.linspace(a,b,max(2,math.ceil((b-a)/pitch)+1)))
        mesh.AddLine(key,sorted(set(dense+[low-pad_air,high+pad_air])))
    mesh.AddLine("z",[-pad_air,*np.linspace(0,h,req["mesh_index"]+3),h+pad_air])
    mesh.SmoothMeshLines("all",air_pitch,1.5)
    for axis in "xyz":
        current=np.array(mesh.GetLines(axis))
        before=current[0]-(current[1]-current[0])*np.arange(1,10)
        after=current[-1]+(current[-1]-current[-2])*np.arange(1,10)
        mesh.AddLine(axis,np.r_[before,after])
    cells=math.prod(len(mesh.GetLines(axis)) for axis in "xyz")
    if cells>int(spec.get("max_cells",1500000)):
        raise ValueError(f"Mesh needs {cells} cells; raise max_cells or revise geometry")
    far=fdtd.CreateNF2FFBox(frequency=f)
    sim_path=str(folder/"sim")
    fdtd.Run(sim_path,numThreads=2,cleanup=False,exact_endcriteria=True)
    port.CalcPort(sim_path,f)
    step=float(spec.get("angle_step_deg",10))
    theta=np.arange(0,180+step/2,step)
    phi=np.arange(0,360,step)
    radius=float(spec["distance_m"])
    transformed=far.CalcNF2FF(sim_path,f,theta,phi,radius=radius,center=[0,0,0],read_cached=False)
    readout=[]
    for i,(freq,amps,lim) in enumerate(lines):
        magnitude=np.asarray(transformed.E_norm[i])
        ti,pi=np.unravel_index(np.argmax(magnitude),magnitude.shape)
        readout.append(_field_line(freq,amps,lim,float(abs(port.if_tot[i])),float(magnitude[ti,pi]),
                                   float(theta[ti]),float(phi[pi])))
    out=dict(cells=cells,mesh_mm=pitch,dielectric_cells=req["mesh_index"]+2,energy_db=criterion,
             source_ohm=feed_r,termination_ohm=load_r,loss_tangent_at_center=loss,center_hz=f0,lines=readout)
    (folder/"fields.json").write_text(json.dumps(out,indent=2,allow_nan=False),encoding="utf-8")


if __name__=="__main__":
    worker_process.isolate_windows_worker()
    solve(Path(sys.argv[1]).resolve())
