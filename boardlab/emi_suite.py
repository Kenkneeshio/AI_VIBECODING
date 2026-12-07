"""Spot-frequency emissions screening for a routed microstrip carrying known current harmonics."""
import json
import math
import os
from pathlib import Path
import shutil
import worker_process


C0 = 299792458.
MU0 = 4e-7 * math.pi


def _positive(value, name):
    v = float(value)
    if not math.isfinite(v) or v <= 0:
        raise ValueError(f"{name} must be finite and positive")
    return v


def _write(path, data):
    path.write_text(json.dumps(data, indent=2, allow_nan=False), encoding="utf-8")


def electrical_runtime():
    here=Path(__file__).resolve().parent
    marker=here/"suite-root.txt"
    root=Path(marker.read_text(encoding="utf-8-sig").strip()) if marker.is_file() else here
    return Path(os.getenv("BOARDLAB_ELECTRICAL_RUNTIME",root/"tool-data/electrical-runtime"))


def _lines(spec, limit_name, rbw):
    lines = []
    for row in spec["lines"]:
        limit = float(row[limit_name])
        if not math.isfinite(limit):
            raise ValueError(f"Invalid {limit_name}")
        lines.append((_positive(row["hz"],"line frequency"),
                      _positive(row["current_rms_a"],"noise current"), limit))
    lines.sort()
    if not lines or len(lines)>512:
        raise ValueError("Provide 1–512 sinusoidal line amplitudes and limits per analysis")
    if any(right[0]-left[0] <= rbw for left,right in zip(lines,lines[1:])):
        raise ValueError("Configured harmonics must be separated by more than one receiver RBW")
    return lines


def _physical_path(board_path,specified,radiated):
    from impedance_suite import _stackup

    path=dict(specified)
    radiation=dict(radiated)
    try:
        saved=_stackup(board_path,{"reference_layer":path["reference_layer"]},include_mask_material=False)
    except ValueError as exc:
        if str(exc)!="The saved board needs an explicit physical KiCad stackup":
            raise
        source=path.get("bench_stackup_source","")
        if not isinstance(source,str) or not source.strip():
            raise ValueError("Board lacks a saved stackup. Describe the measured or design stackup in path.bench_stackup_source") from exc
        values={name:_positive(path[name],name) for name in ("height_mm","epsilon_r","copper_um")}
        source=f"Explicit bench model: {source.strip()}"
        saved={}
    else:
        values=dict(height_mm=saved["h"],epsilon_r=saved["er"],copper_um=1000*saved["t"])
        source="Saved KiCad stackup"
        for key,value in values.items():
            if key in path and not math.isclose(float(path[key]),value,rel_tol=1e-6,abs_tol=1e-9):
                raise ValueError(f"Configured {key}={path[key]} disagrees with saved board value {value:g}")
    if radiation.get("engine")=="openems_nf2ff":
        dielectric_loss=saved.get("loss_tangent")
        if dielectric_loss is None:
            if "loss_tangent" not in radiation:
                raise ValueError("Supply radiated.loss_tangent for a dielectric without a saved loss tangent")
        else:
            if "loss_tangent" in radiation and not math.isclose(float(radiation["loss_tangent"]),dielectric_loss,rel_tol=1e-6,abs_tol=1e-9):
                raise ValueError(f"Configured dielectric loss tangent disagrees with saved board value {dielectric_loss:g}")
            radiation["loss_tangent"]=dielectric_loss
    path.update(values)
    return path,radiation,dict(source=source,**values,loss_tangent=radiation.get("loss_tangent"),
                               saved_mask_thickness_mm=saved.get("mask_mm"),saved_mask_present=saved.get("mask_present"),
                               reference=path["reference_layer"])


def _trace(board_path, spec):
    import pcbnew as k
    import numpy as np

    board = k.LoadBoard(str(board_path))
    ref_layer = board.GetLayerID(spec["reference_layer"])
    ref_net = spec["reference_net"]
    net = spec["net"]
    if not ref_net or ref_net == net:
        raise ValueError("Specify distinct signal and reference nets")
    items = [t for t in board.GetTracks() if t.GetNetname()==net]
    if not items or any(t.GetClass() not in ("PCB_TRACK","PCB_ARC") or t.GetLayer()!=k.F_Cu for t in items):
        raise ValueError("EMI path requires a routed, single-layer F.Cu path without vias")
    layers = list(board.GetEnabledLayers().CuStack())
    if len(layers)<2 or ref_layer != layers[1]:
        raise ValueError("Reference copper must be the nearest enabled copper layer below F.Cu")
    pad_items = [(f"{fp.GetReference()}.{p.GetNumber()}",p) for fp in board.GetFootprints()
                 for p in fp.Pads() if p.GetNetname()==net]
    pads = dict(pad_items)
    if len(pad_items)!=2 or set(pads)!={spec["from_pad"],spec["to_pad"]} or len(pads)!=2:
        raise ValueError(f"{net} must contain exactly the two named source/receiver pads")
    xy = lambda v:(v.x,v.y)
    current,goal = [xy(pads[spec[key]].GetPosition()) for key in ("from_pad","to_pad")]
    adj = {}
    for n,item in enumerate(items):
        for p in (item.GetStart(),item.GetEnd()):
            adj.setdefault(xy(p),[]).append(n)
    if (len(adj.get(current,[]))!=1 or len(adj.get(goal,[]))!=1 or any(len(e)>2 for e in adj.values())
        or any(z.GetNetname()==net and not z.GetIsRuleArea() for z in board.Zones())):
        raise ValueError("Expected two center-connected terminals and one unbranched trace path")
    ref_zones = [z for z in board.Zones() if z.GetNetname()==ref_net and not z.GetIsRuleArea()
                 and z.HasFilledPolysForLayer(ref_layer)]
    ref_tracks = [t for t in board.GetTracks() if t.GetClass() in ("PCB_TRACK","PCB_ARC")
                  and t.GetNetname()==ref_net and t.GetLayer()==ref_layer]
    if not ref_tracks and not ref_zones:
        raise ValueError("No saved fill or reference trace on the named reference layer")
    used = set()
    points = [current]
    widths = []
    while current != goal:
        options = set(adj.get(current,[]))-used
        if len(options)!=1:
            raise ValueError("Centerline disconnected or branched")
        n = options.pop()
        used.add(n)
        item = items[n]
        start,end = xy(item.GetStart()),xy(item.GetEnd())
        path = [start,end]
        if item.GetClass()=="PCB_ARC":
            item=item if isinstance(item,k.PCB_ARC) else k.Cast_to_PCB_ARC(item)
            center = np.asarray(xy(item.GetCenter()))
            angles = [math.atan2(p[1]-center[1],p[0]-center[0]) for p in
                      [start,xy(item.GetMid()),end]]
            angles = np.unwrap(angles)
            count = max(2,math.ceil(abs(angles[-1]-angles[0])/math.radians(3)))
            path = [tuple(center + item.GetRadius()*np.array([math.cos(a),math.sin(a)]))
                    for a in np.linspace(angles[0],angles[-1],count+1)]
            path[0],path[-1] = start,end
        if current != start:
            path.reverse()
        points.extend(path[1:])
        widths.extend([k.ToMM(item.GetWidth())]* (len(path)-1))
        current = path[-1]
    if len(used)!=len(items):
        raise ValueError("Signal net contains disconnected copper")
    pts = np.asarray(points,dtype=float)*1e-6
    if len(widths)>8192:
        raise ValueError("EMI model exceeds 8192 trace segments")
    lengths = np.linalg.norm(np.diff(pts,axis=0),axis=1)
    if np.any(lengths<=0) or min(widths)<=0:
        raise ValueError("Invalid trace geometry")
    # Screen the footprint of the return current using centerline and two side samples.
    h = _positive(spec["height_mm"],"dielectric height")
    for a,b,length,width in zip(pts[:-1],pts[1:],lengths,widths):
        d=(b-a)/length
        normal=np.array([-d[1],d[0]])
        for p in np.linspace(a,b,max(2,math.ceil(length/.1)+1)):
            for offset in (-width/2-h,0.,width/2+h):
                coord=p+normal*offset
                v=k.VECTOR2I(k.FromMM(float(coord[0])),k.FromMM(float(coord[1])))
                if not (any(z.HitTestFilledArea(ref_layer,v) for z in ref_zones)
                        or any(t.HitTest(v) for t in ref_tracks)):
                    raise ValueError(f"Reference gap under {net} near ({coord[0]:.3f},{coord[1]:.3f}) mm")
    return pts, lengths, widths


def _interconnect(lengths_mm,widths_mm,h,er,copper_um):
    """Quasi-static microstrip per-length L/C and nominal 20 °C copper resistance."""
    r,l,c,delay = 0.,0.,0.,0.
    for mm,w in zip(lengths_mm,widths_mm):
        u=w/h
        ee=(er+1)/2+(er-1)/2*(1/math.sqrt(1+12/u)+(.04*(1-u)**2 if u<1 else 0))
        if u<=1:
            z=60/math.sqrt(ee)*math.log(8/u+u/4)
        else:
            z=120*math.pi/(math.sqrt(ee)*(u+1.393+.667*math.log(u+1.444)))
        dt=mm*1e-3*math.sqrt(ee)/C0
        delay+=dt
        l+=z*dt
        c+=dt/z
        r+=.01724*mm/(copper_um*w)
    return dict(series_r_ohm=r,series_l_h=l,shunt_c_f=c,flight_s=delay)


def _conducted(work, config, lines, path):
    rt=electrical_runtime()
    exe=config.get("executable") or shutil.which("ngspice") or rt/"Qucs-S/bin/ngspice_con.exe"
    receiver=_positive(config.get("receiver_ohm",50),"receiver impedance")
    isolating_l=_positive(config.get("lisn_l_h",50e-6),"LISN inductance")
    feed_r=_positive(config.get("lisn_series_ohm",5),"feed resistance")
    coupling_c=_positive(config.get("coupling_f",.1e-6),"coupling capacitance")
    source_r=_positive(config.get("dut_shunt_ohm",1000),"Norton parallel impedance")
    deck=["BoardLab one-line RF noise fixture","Iharm 0 dut DC 0 AC 1",f"Rdut dut 0 {source_r}",
          f"Rtrace dut mid {path['series_r_ohm']}",f"Ltrace mid port {path['series_l_h']}",
          f"Csrc dut 0 {path['shunt_c_f']/2}",f"Cport port 0 {path['shunt_c_f']/2}",
          f"Llisn port vfeed {isolating_l}",f"Rfeed vfeed 0 {feed_r}",
          f"Ccouple port receiver {coupling_c}",f"Rreceiver receiver 0 {receiver}",
          ".control","set noaskquit","set wr_singlescale","set numdgt=15"]
    for i,(f,_,_) in enumerate(lines):
        deck.extend([f"ac lin 1 {f:.17g} {f:.17g}",f"wrdata line-{i}.dat vm(receiver)"])
    deck+=["quit",".endc",".end"]
    (work/"fixture.cir").write_text("\n".join(deck)+"\n",encoding="ascii")
    proc=worker_process.run([str(exe),"-b","-o","ngspice.log","fixture.cir"],cwd=work,
                        capture_output=True,timeout=120)
    log=(work/"ngspice.log").read_text(errors="replace") if (work/"ngspice.log").is_file() else ""
    if proc.returncode or re_error(log):
        raise RuntimeError("ngspice fixture failed. Inspect ngspice.log")
    values=[]
    for i,(hz,amps,limit) in enumerate(lines):
        cols=(work/f"line-{i}.dat").read_text().split()
        if len(cols)!=2 or not math.isclose(float(cols[0]),hz,rel_tol=1e-6):
            raise ValueError(f"Unexpected ngspice output at {hz:g} Hz")
        gain=_positive(cols[1],"fixture transimpedance")
        level=20*math.log10(amps*gain*1e6)
        values.append(dict(hz=hz,current_rms_a=amps,transfer_ohm=gain,receiver_v_rms=amps*gain,
                           dbuv=level,limit_dbuv=limit,margin_db=limit-level))
    return dict(engine="ngspice AC",lines=values,fixture=dict(receiver_ohm=receiver,lisn_l_h=isolating_l,
                lisn_series_ohm=feed_r,coupling_f=coupling_c,dut_shunt_ohm=source_r),
                stimulus="Norton current into DUT pad relative to RF fixture ground. The opposite pad feeds the LISN.")


def re_error(log):
    return not log.strip() or any(s in log.lower() for s in ("fatal error","error:","analysis aborted"))


def _field_per_amp(points_mm,height_mm,distance_m,step_deg,frequencies):
    """Evaluate -jωμ/(4π) ∮ dl exp(-jkR)/R for a closed filament and its PEC image."""
    import numpy as np

    pts=np.array(points_mm,dtype=float)*1e-3
    pts-=.5*(pts.min(axis=0)+pts.max(axis=0))
    pts[:,1]*=-1  # KiCad Y increases down the board.
    up=np.column_stack([pts,np.full(len(pts),height_mm*1e-3)])
    down=up[::-1].copy()
    down[:,2]*=-1
    contour=np.vstack([up,down,up[0]])
    increments=np.diff(contour,axis=0)
    q,w=np.polynomial.legendre.leggauss(6)
    positions=(contour[:-1,None,:]+(q[None,:,None]+1)*.5*increments[:,None,:]).reshape(-1,3)
    weighted=(increments[:,None,:]*(w[None,:,None]/2)).reshape(-1,3)
    extent=float(np.max(np.linalg.norm(contour,axis=1)))
    if distance_m<5*extent:
        raise ValueError("Observation sphere must enclose the source, at least five source radii away")
    polar=np.arange(0,90+step_deg/2,step_deg)
    azimuth=np.arange(0,360,step_deg)
    angles=np.array([(t,p) for t in polar for p in (azimuth if t else [0])])
    theta,phi=np.deg2rad(angles).T
    observers=distance_m*np.column_stack([np.sin(theta)*np.cos(phi),np.sin(theta)*np.sin(phi),np.cos(theta)])
    best={hz:(0.,0.,0.) for hz in frequencies}
    for ix in range(0,len(observers),8):
        ds=np.linalg.norm(observers[ix:ix+8,None,:]-positions[None,:,:],axis=2)
        for hz in frequencies:
            omega=2*math.pi*hz
            # A common carrier phase has no effect on the field magnitude.
            kernel=np.exp(-1j*omega*(ds-distance_m)/C0)/ds
            fields=omega*MU0/(4*math.pi)*(kernel@weighted)
            amps=np.linalg.norm(fields,axis=1)
            pos=int(np.argmax(amps))
            if amps[pos]>best[hz][0]:
                t,p=angles[ix+pos]
                best[hz]=(float(amps[pos]),float(t),float(p))
    return best


def run_emi(board_path, schematic_path, output_dir, config, cli=None, on_progress=None):
    """Compare isolated spectral lines to supplied design masks, returning a check record."""
    work=Path(output_dir).resolve()/"emi"
    try:
        work.mkdir(parents=True,exist_ok=False)
        from emissions_masks import resolve_masks
        config, references=resolve_masks(config)
        if not str(config["excitation_source"]).strip():
            raise ValueError("Describe where the harmonic currents and screening limits came from")
        ps,rad,stackup=_physical_path(board_path,config["path"],config["radiated"])
        pts,lengths,widths=_trace(board_path,ps)
        h=_positive(ps["height_mm"],"dielectric height")
        er=_positive(ps.get("epsilon_r",4.2),"relative permittivity")
        if er<1:
            raise ValueError("Microstrip substrate requires relative permittivity ≥1")
        copper=_positive(ps.get("copper_um",35),"copper thickness")
        model=_interconnect(lengths,widths,h,er,copper)
        cond=config["conducted"]
        cbw=_positive(cond.get("rbw_hz",9000),"conducted RBW")
        rbw=_positive(rad.get("rbw_hz",120000),"radiated RBW")
        c_lines=_lines(cond,"limit_dbuv",cbw)
        r_lines=_lines(rad,"limit_dbuv_m",rbw)
        mode=rad.get("engine","image_current")
        if mode not in ("image_current","openems_nf2ff"):
            raise ValueError("Choose image_current or openems_nf2ff for radiated.engine")
        compact_lines=c_lines+r_lines if mode=="image_current" else c_lines
        if model["flight_s"]*max(r[0] for r in compact_lines)>.1:
            raise ValueError("Path exceeds 0.1 guided wavelength. Distributed currents require a full-wave source model.")
        if on_progress:
            on_progress("emi","Solving ngspice line-to-receiver transfer")
        conducted=_conducted(work,cond,c_lines,model)
        conducted["receiver_rbw_hz"]=cbw
        radius=_positive(rad["distance_m"],"receiver distance")
        step=_positive(rad.get("angle_step_deg",10),"angular increment")
        if not 2<=step<=30 or not math.isclose(90/step,round(90/step)):
            raise ValueError("Angular increment must divide 90° and be within 2–30°")
        if mode=="openems_nf2ff":
            from em_nf2ff import run_nf2ff
            radiated=run_nf2ff(work,board_path,ps,rad,r_lines,on_progress)
            radiated["receiver_rbw_hz"]=rbw
            values=radiated["lines"]
        else:
            if on_progress:
                on_progress("emi","Integrating three-dimensional electric field around the routed current path")
            fields=_field_per_amp(pts,h,radius,step,[r[0] for r in r_lines])
            values=[]
            for hz,amps,limit in r_lines:
                factor,theta,phi=fields[hz]
                value=_positive(factor*amps,"electric field")
                db=20*math.log10(value*1e6)
                values.append(dict(hz=hz,current_rms_a=amps,e_rms_v_m=value,dbuv_m=db,limit_dbuv_m=limit,
                                   margin_db=limit-db,theta_deg=theta,phi_deg=phi))
            radiated=dict(engine="Retarded vector-potential integration over a closed filament and PEC image",
                          stimulus="Specified uniform differential current in the signal trace and ideal image return in homogeneous air.",
                          lines=values,distance_m=radius,angle_step_deg=step,receiver_rbw_hz=rbw,
                          polarization="Total RMS vector magnitude, maximum over sampled upper-hemisphere directions.")
        radiated_comparisons=[v for mesh in radiated["meshes"] for v in mesh["lines"]] if mode=="openems_nf2ff" else values
        least=min(v["margin_db"] for v in conducted["lines"]+radiated_comparisons)
        if mode=="openems_nf2ff":
            radiated["worst_mesh_margin_db"]=min(v["margin_db"] for v in radiated_comparisons)
            radiated["limit_agreement"]=all((c["margin_db"]>=0)==(f["margin_db"]>=0)
                                           for c,f in zip(radiated["meshes"][0]["lines"],values))
        converged=radiated.get("converged",True)
        report=dict(name="emi",status="pass" if least>=0 and converged else "fail",
                    detail=f"Isolated-tone emissions screen: {len(c_lines)} conducted and {len(r_lines)} radiated. Worst margin {least:.2f} dB.",
                    worst_margin_db=least,board=str(Path(board_path).resolve()),path=ps,path_mm=float(sum(lengths)),
                    widths_mm=sorted(set(widths)),microstrip=model,excitation_source=config["excitation_source"],
                    conducted=conducted,radiated=radiated,limit_references=references,stackup=stackup,
                    detector="RMS amplitude of individually resolved continuous sinusoidal lines.",
                    scope="Project-supplied spot limits, one power line, one specified differential current path. Positive margin is below the supplied limit.",
                    unassessed=["Unspecified frequencies, broadband modulation, quasi-peak and average receiver response",
                                "Real connectors, cable common-mode currents, enclosure and other nets",
                                "Conducted and radiated immunity, ESD, EFT, surge, and regulatory certification"])
        if not converged:
            report["detail"]+=" Field decay or two-mesh agreement did not meet the requested criterion."
        if not radiated.get("limit_agreement",True):
            report["detail"]+=" The coarse and fine mesh disagree on a spectral-line limit crossing."
        if mode=="image_current":
            report["unassessed"].append("Finite reference plane, material interfaces and spatial current redistribution")
        if stackup.get("saved_mask_present"):
            report["unassessed"].append("Saved outer solder mask omitted from the microstrip and radiated-field models")
        _write(work/"result.json",report)
        for section,data,key,limit in [("conducted",conducted["lines"],"dbuv","limit_dbuv"),
                                       ("radiated",values,"dbuv_m","limit_dbuv_m")]:
            _write(work.parent/f"emi-{section}-curves.json",dict(x_label="Frequency (Hz)",
                   y_label="dBµV" if section=="conducted" else "dBµV/m",
                   series=[dict(name=label,x=[v["hz"] for v in data],y=[v[m] for v in data])
                           for label,m in [("Estimated",key),("Design limit",limit)]]))
        return report
    except Exception as exc:
        return dict(name="emi",status="error",detail=f"EMI assessment unavailable: {exc}")
