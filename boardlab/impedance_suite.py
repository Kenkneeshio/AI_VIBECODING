"""Field-solved tuning for isolated, uniform top-side microstrip trunks in KiCad 9."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import itertools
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
from PIL import Image, ImageDraw

import route_board


def _positive(value, name):
    if type(value) not in (float,int) or not math.isfinite(value) or value<=0:
        raise ValueError(f"{name} must be a finite positive number")
    return float(value)


def _options(config):
    allowed={"ground_net","reference_layer","lines","atlc","launch_mm","max_delta_ohm"}
    if not isinstance(config,dict) or set(config)-allowed:
        raise ValueError(f"Unknown impedance configuration; expected {sorted(allowed)}")
    lines=config.get("lines")
    if not isinstance(lines,list) or not 1<=len(lines)<=8:
        raise ValueError("Supply 1 to 8 impedance lines")
    used=set()
    options=[]
    for line in lines:
        if not isinstance(line,dict) or set(line)-{"net","pair","target_ohm","tolerance_ohm","widths_mm","gaps_mm"}:
            raise ValueError("Unexpected impedance line keys")
        if ("net" in line)==("pair" in line):
            raise ValueError("Each line needs either a net or a pair")
        nets=line.get("pair",[line.get("net")])
        if (not isinstance(nets,list) or len(nets)!=(2 if "pair" in line else 1)
                or not all(isinstance(n,str) and n for n in nets) or len(set(nets))!=len(nets) or used.intersection(nets)):
            raise ValueError("Lines must name distinct signal nets")
        used.update(nets)
        target=_positive(line.get("target_ohm",100 if len(nets)==2 else 50),"target_ohm")
        tolerance=_positive(line.get("tolerance_ohm",target*0.05),"tolerance_ohm")
        if "gaps_mm" in line and len(nets)!=2:
            raise ValueError("gaps_mm applies to a pair")
        def candidates(key, defaults):
            values=line.get(key,defaults)
            if not isinstance(values,list) or not 1<=len(values)<=24:
                raise ValueError(f"{key} must contain 1 to 24 candidate dimensions")
            return sorted({_positive(v,key) for v in values})
        widths=candidates("widths_mm",[.24,.28,.32,.36,.4,.44,.48])
        gaps=candidates("gaps_mm",[.16,.22,.28,.34]) if len(nets)==2 else [None]
        if len(widths)*len(gaps)>96:
            raise ValueError("Limit each line to 96 field-solver candidates")
        options.append(dict(nets=nets,target=target,tolerance=tolerance,widths=widths,gaps=gaps))
    if config.get("ground_net","GND") in used:
        raise ValueError("Reference and signal nets must differ")
    return options


def _stackup(path, config, *, include_mask_material=True):
    from synthesize import TOKEN, token_value, items
    text=Path(path).read_text(encoding="utf-8")
    match=re.search(r"\(stackup\s",text)
    if not match:
        raise ValueError("The saved board needs an explicit physical KiCad stackup")
    stack=[[]]
    for token in TOKEN.finditer(text,match.start()):
        v=token.group()
        if v=="(":
            node=[]
            stack[-1].append(node)
            stack.append(node)
        elif v==")":
            stack.pop()
            if len(stack)==1:
                break
        else:
            stack[-1].append(v)
    layers=items(stack[0][0],"layer")
    names=[token_value(v[1]) for v in layers]
    top=names.index("F.Cu")
    reference=config.get("reference_layer","B.Cu")
    if top+2>=len(names) or names[top+2]!=reference or not reference.endswith(".Cu"):
        raise ValueError("Require a homogeneous dielectric between F.Cu and the immediately adjacent reference copper")
    substrate=layers[top+1]
    if "addsublayer" in substrate or items(substrate,"add_sublayer") or items(substrate,"addsublayer"):
        raise ValueError("Multiple dielectric sublayers are unsupported")
    def prop(node,key):
        entries=items(node,key)
        if len(entries)!=1:
            raise ValueError(f"Missing or ambiguous stackup {key} for {node[1]}")
        return _positive(float(token_value(entries[0][1])),key)
    if token_value(items(substrate,"type")[0][1]) not in {"core","prepreg"}:
        raise ValueError("Missing core or prepreg in stackup")
    mask_mm=0.0
    mask_er=1.0
    if "F.Mask" in names:
        mask=layers[names.index("F.Mask")]
        mask_mm=prop(mask,"thickness") if include_mask_material or items(mask,"thickness") else None
        mask_er=prop(mask,"epsilon_r") if include_mask_material else None
    losses=items(substrate,"loss_tangent")
    loss=float(token_value(losses[0][1])) if losses else None
    if len(losses)>1 or (loss is not None and (not math.isfinite(loss) or loss<0)):
        raise ValueError("Stackup dielectric loss tangent must be unambiguous, finite and nonnegative")
    result=dict(h=prop(substrate,"thickness"),er=prop(substrate,"epsilon_r"),
                t=prop(layers[top],"thickness"),mask_mm=mask_mm,mask_er=mask_er,
                mask_present="F.Mask" in names,reference=reference,ground=config.get("ground_net","GND"),loss_tangent=loss)
    if not 1<=result["er"]<=40 or (mask_er is not None and not 1<=mask_er<=40) or result["t"]>=result["h"]:
        raise ValueError("Unsupported permittivity or copper/dielectric thickness")
    return result


def _atlc(config):
    cache=Path(os.environ.get("LOCALAPPDATA",Path.home()))/"KiCadCircuitSuite/tools/atlc/atlc.exe"
    name=config.get("atlc") or os.environ.get("BOARDLAB_ATLC") or shutil.which("atlc") or cache
    exe=Path(name).resolve(strict=True)
    return str(exe)


def _pixel_section(width, gap, h, er, thickness, mask, mask_er, cells, margin):
    # A grounded lid and side walls approximate the remote boundary. Repeat the
    # final solve in a larger box; the lower boundary represents the PCB plane.
    pitch=h/cells
    wp=max(1,round(width/pitch))
    gp=round(gap/pitch) if gap is not None else 0
    tp=max(1,round(thickness/pitch))
    mp=max(1,round(mask/pitch)) if mask else 0
    if gap is not None and gp<2:
        raise ValueError("Pair gap is too small for the cross-section mesh")
    span=2*wp+gp if gap is not None else wp
    side=margin*cells
    nx=((span+2*side+4+3)//4)*4
    ny=2+margin*cells+tp+mp+cells+2
    if max(nx,ny)>2200 or nx*ny>650000:
        raise ValueError("Cross-section exceeds the supported mesh size")
    im=Image.new("RGB",(nx,ny),"white")
    draw=ImageDraw.Draw(im)
    y=ny-2-cells
    draw.rectangle((0,y,nx-1,ny-3),fill="#112233")
    if mp:
        draw.rectangle((0,y-mp,nx-1,y-1),fill="#776655")
    x=(nx-span)//2
    stripes=[(x,"#ff0000")]
    if gap is not None:
        stripes.append((x+wp+gp,"#0000ff"))
    for start,color in stripes:
        if mp:
            draw.rectangle((start-mp,y-tp-mp,start+wp-1+mp,y-1),fill="#776655")
        draw.rectangle((start,y-tp,start+wp-1,y-1),fill=color)
    draw.rectangle((0,0,nx-1,ny-1),outline="#00ff00",width=2)
    return im,dict(pitch_mm=pitch,width_mm=wp*pitch,gap_mm=gp*pitch if gap is not None else None,
                   copper_mm=tp*pitch,mask_mm=mp*pitch,domain_px=[nx,ny],boundary_margin_h=margin)


@lru_cache(maxsize=400)
def _solve(exe, stamp, w, gap, h, er, t, mask, mask_er, cells, margin):
    im,raster=_pixel_section(w,gap,h,er,t,mask,mask_er,cells,margin)
    with tempfile.TemporaryDirectory(prefix="boardlab-atlc-") as folder:
        im.save(Path(folder)/"section.bmp")
        cmd=[exe,"-s","-S","-c","0.00004","-d",f"112233={er:.12g}"]
        if mask:
            cmd+=["-d",f"776655={mask_er:.12g}"]
        res=worker_process.run([*cmd,"section.bmp"],cwd=folder,timeout=120,capture_output=True,text=True,errors="replace")
    key="Zdiff" if gap is not None else "Zo"
    m=re.search(rf"\b{key}=\s*([\d.eE+-]+)",res.stdout)
    if res.returncode or not m:
        raise ValueError(f"atlc failed to report {key}: {(res.stderr+res.stdout)[-500:]}")
    ohms=_positive(float(m[1]),"solver impedance")
    return dict(ohm=ohms,mode=key,console=res.stdout.strip(),raster=raster)


def _field(engine, stack, w, gap, stage):
    cells,margin={"search":(12,7),"check":(24,9),"refined":(36,10)}[stage]
    return _solve(engine,os.stat(engine).st_mtime_ns,w,gap,stack["h"],stack["er"],stack["t"],
                  stack["mask_mm"],stack["mask_er"],cells,margin)


def _point(p):
    return pcb.ToMM(p.x),pcb.ToMM(p.y)


@dataclass(frozen=True)
class Axes:
    """Orthonormal axes for the requested line only, in KiCad's x/y convention."""
    ux: float
    uy: float

    def local(self,point):
        x,y=point
        return self.ux*x+self.uy*y,-self.uy*x+self.ux*y

    def world(self,point):
        x,y=point
        return self.ux*x-self.uy*y,self.uy*x+self.ux*y


def _shape_polygon(points):
    poly=pcb.SHAPE_POLY_SET()
    poly.NewOutline()
    for x,y in points:
        poly.Append(round(x*1e6),round(y*1e6))
    return poly


def _touches(item,layer,guard):
    if layer!=pcb.F_Mask and not item.GetBoundingBox().Intersects(guard.BBox()):
        return False
    shape=pcb.SHAPE_POLY_SET()
    item.TransformShapeToPolygon(shape,layer,0,1000,pcb.ERROR_OUTSIDE)
    overlap=pcb.SHAPE_POLY_SET()
    overlap.BooleanIntersection(guard,shape)
    return overlap.Area()>0


def _lanes(board, option):
    groups=route_board.by_net(board)
    result=[]
    axes=None
    for name in option["nets"]:
        pads=groups.get(name,[])
        if len(pads)!=2 or not all(p.IsOnLayer(pcb.F_Cu) for p in pads):
            raise ValueError(f"{name}: need exactly two F.Cu terminal pads")
        ends=sorted(_point(p.GetPosition()) for p in pads)
        if axes is None:
            length=math.dist(*ends)
            if length<6:
                raise ValueError(f"{name}: pad anchors must be at least 6 mm apart")
            axes=Axes((ends[1][0]-ends[0][0])/length,(ends[1][1]-ends[0][1])/length)
        ends=sorted(axes.local(p) for p in ends)
        if abs(ends[0][1]-ends[1][1])>0.000003 or ends[1][0]-ends[0][0]<5.999999:
            raise ValueError(f"{name}: expected parallel terminal axes at least 6 mm long")
        result.append((name,ends[0][0],ends[1][0],ends[0][1]))
    if len(result)==2 and (math.dist(result[0][1:3],result[1][1:3])>0.000003 or abs(result[0][3]-result[1][3])<0.000003):
        raise ValueError("Pair needs distinct normal positions and aligned launches")
    return axes,sorted(result,key=lambda a:a[3])


def _segments(board, axes, lane, allow_empty):
    name,x0,x1,y=lane
    tracks=route_board.tracks_in(board,name)
    if allow_empty and not tracks:
        return []
    pieces=[]
    for t in tracks:
        if (allow_empty and t.IsLocked()) or t.GetClass()!="PCB_TRACK" or t.GetLayer()!=pcb.F_Cu:
            raise ValueError(f"{name}: locked tracks, arcs, vias and other layers are outside the tuning scope")
        a,b=sorted((axes.local(_point(t.GetStart())),axes.local(_point(t.GetEnd()))))
        if b[0]<=a[0]:
            raise ValueError(f"{name}: unsupported non-monotone route")
        pieces.append((a,b,pcb.ToMM(t.GetWidth())))
    pieces.sort()
    if (not pieces or math.dist(pieces[0][0],(x0,y))>0.000003 or math.dist(pieces[-1][1],(x1,y))>0.000003
            or any(math.dist(a[1],b[0])>0.0000015 for a,b in zip(pieces,pieces[1:]))):
        raise ValueError(f"{name}: unsupported branch, off-centre pad anchor or disconnected copper")
    return pieces


def _eligible_geometry(parts, lane, launch, pair):
    # Refuse to erase user-defined meanders. Retuning permits original straight
    # tracks and our symmetric 45-degree fan-ins only.
    if not parts:
        return
    name,x0,x1,y=lane
    if all(abs(a[1]-y)<.000003 and abs(b[1]-y)<.000003 for a,b,w in parts):
        return
    if not pair:
        raise ValueError(f"{name}: custom routed geometry is outside tuning scope")
    body=[p for p in parts if p[0][0]<=x0+launch+3e-6 and p[1][0]>=x1-launch-3e-6 and abs(p[0][1]-p[1][1])<3e-6]
    if len(body)!=1:
        raise ValueError(f"{name}: expected one parallel body segment")
    expected=_coords(lane,body[0][0][1],launch)
    actual=[parts[0][0],*[b for _,b,_ in parts]]
    if len(expected)!=len(actual) or any(math.dist(p,q)>4e-6 for p,q in zip(actual,expected)):
        raise ValueError(f"{name}: routed geometry differs from supported fan-in")


def _coords(lane,ybody,launch):
    _,x0,x1,y=lane
    d=abs(y-ybody)
    if d>launch or x0+2*launch>=x1:
        raise ValueError("Not enough space for equal-length, 45-degree pair launches")
    if d<1e-6:
        return [(x0,y),(x1,y)]
    points=[(x0,y),(x0+launch-d,y),(x0+launch,ybody),(x1-launch,ybody),(x1-launch+d,y),(x1,y)]
    return [p for i,p in enumerate(points) if not i or math.dist(p,points[i-1])>1e-6]


def _replace(board,geometry,width,gap,launch):
    axes,lanes=geometry
    middle=sum(l[3] for l in lanes)/len(lanes)
    groups=route_board.by_net(board)
    original={}
    for lane in lanes:
        name=lane[0]
        _eligible_geometry(_segments(board,axes,lane,True),lane,launch,len(lanes)==2)
        pads=sorted((_point(p.GetPosition()) for p in groups[name]),key=axes.local)
        original[name]=(route_board.tracks_in(board,name),pads,board.GetNetcodeFromNetname(name))
    for index,lane in enumerate(lanes):
        name=lane[0]
        tracks,fixed,netcode=original[name]
        route_board.discard_copper(board,tracks)
        y=middle if gap is None else middle+(index-.5)*(width+gap)
        points=_coords(lane,y,launch)
        points=[axes.world(p) for p in points]
        points[0],points[-1]=fixed
        for a,b in zip(points,points[1:]):
            part=pcb.PCB_TRACK(board)
            part.SetStart(route_board.vec(a))
            part.SetEnd(route_board.vec(b))
            part.SetWidth(pcb.FromMM(width))
            part.SetLayer(pcb.F_Cu)
            part.SetNetCode(netcode)
            board.Add(part)


def _plane(board,stack,guard):
    layer=board.GetLayerID(stack["reference"])
    for zone in board.Zones():
        if (zone.GetIsRuleArea() or zone.GetNetname()!=stack["ground"] or
                not zone.IsOnLayer(layer) or not zone.HasFilledPolysForLayer(layer)):
            continue
        polys=zone.GetFilledPolysList(layer)
        connected=list(board.GetConnectivity().GetConnectedPads(zone))
        for i in range(polys.OutlineCount()):
            island=pcb.SHAPE_POLY_SET()
            island.AddOutline(polys.COutline(i))
            for j in range(polys.HoleCount(i)):
                island.AddHole(polys.CHole(i,j),0)
            missing=pcb.SHAPE_POLY_SET()
            missing.BooleanSubtract(guard,island)
            if missing.Area()>0:
                continue
            for p in connected:
                if not p.IsOnLayer(layer) or p.GetNetname()!=stack["ground"]:
                    continue
                pad=pcb.SHAPE_POLY_SET()
                p.TransformShapeToPolygon(pad,layer,0,1000,pcb.ERROR_INSIDE)
                contact=pcb.SHAPE_POLY_SET()
                contact.BooleanIntersection(pad,island)
                if contact.Area()>0:
                    return p.GetParentFootprint().GetReference()+"."+p.GetNumber()
    raise ValueError("Uniform section lacks continuous filled reference copper connected to a physical ground pad")


def _section(board,stack,opt,launch):
    axes,lanes=_lanes(board,opt)
    _,x0,x1,_=lanes[0]
    # Discard launch discontinuities and the field-fringing region near endpoints.
    trim=launch+3*stack["h"]
    left,right=x0+trim,x1-trim
    if right-left<4*stack["h"]:
        raise ValueError("Uniform section too short relative to substrate height")
    rows=[]
    for lane in lanes:
        parts=_segments(board,axes,lane,False)
        _eligible_geometry(parts,lane,launch,len(lanes)==2)
        body=[p for p in parts if p[0][0]<right and p[1][0]>left]
        if not body:
            raise ValueError(f"{lane[0]}: uniform copper required")
        y,width=body[0][0][1],body[0][2]
        if any(abs(a[1]-y)>3e-6 or abs(b[1]-y)>3e-6 or abs(w-width)>1e-6 for a,b,w in body):
            raise ValueError(f"{lane[0]}: uniform copper required")
        rows.append(((y,width),sum(math.dist(a,b) for a,b,_ in parts)))
    width=rows[0][0][1]
    gap=None
    if len(rows)==2:
        if abs(rows[1][0][1]-width)>1e-6 or abs(rows[0][1]-rows[1][1])>0.00001:
            raise ValueError("Pair copper must have matched widths and symmetric electrical path lengths")
        gap=round(rows[1][0][0]-rows[0][0][0]-width,6)
        if gap<=0:
            raise ValueError("Pair crossed or overlapped")
    margin=10*stack["h"]
    low=min(v[0][0] for v in rows)-width/2-margin
    high=max(v[0][0] for v in rows)+width/2+margin
    corners=[axes.world(p) for p in ((left,low),(right,low),(right,high),(left,high))]
    guard=_shape_polygon(corners)
    for item in board.GetTracks():
        if item.IsOnLayer(pcb.F_Cu) and item.GetNetname() not in opt["nets"] and _touches(item,pcb.F_Cu,guard):
            raise ValueError("Nearby top-side copper falls within the modeled field region")
    for pad in board.GetPads():
        if pad.IsOnLayer(pcb.F_Cu) and _touches(pad,pcb.F_Cu,guard):
            raise ValueError("A terminal or neighboring pad falls within the modeled uniform section")
        if stack["mask_present"] and pad.IsOnLayer(pcb.F_Mask) and _touches(pad,pcb.F_Mask,guard):
            raise ValueError("A pad mask opening changes the modeled cross-section")
    for zone in board.Zones():
        if not zone.GetIsRuleArea() and zone.IsOnLayer(pcb.F_Cu) and zone.HasFilledPolysForLayer(pcb.F_Cu):
            overlap=pcb.SHAPE_POLY_SET()
            overlap.BooleanIntersection(guard,zone.GetFilledPolysList(pcb.F_Cu))
            if overlap.Area()>0:
                raise ValueError("Top-side pour couples to the microstrip section")
    for item in board.GetDrawings():
        if item.GetLayer() in (pcb.F_Cu,pcb.F_Mask) and _touches(item,item.GetLayer(),guard):
            raise ValueError("Top-side artwork changes the modeled cross-section")
    for fp in board.GetFootprints():
        for graphic in fp.GraphicalItems():
            if graphic.GetLayer() in (pcb.F_Cu,pcb.F_Mask) and _touches(graphic,graphic.GetLayer(),guard):
                raise ValueError("Footprint artwork changes the modeled cross-section")
    ground_pad=_plane(board,stack,guard)
    return dict(nets=opt["nets"],centerline_nets=[lane[0] for lane in lanes],width_mm=width,gap_mm=gap,ground_pad=ground_pad,
                uniform_length_mm=right-left,uniform_x_mm=[left,right],path_lengths_mm=[r[1] for r in rows],
                axis_unit_xy=[axes.ux,axes.uy],guard_polygon_xy_mm=corners,
                uniform_centerlines_xy_mm=[[axes.world((left,v[0][0])),axes.world((right,v[0][0]))] for v in rows])


def _assess(engine,stack,opt,w,gap,max_delta):
    coarse=_field(engine,stack,w,gap,"check")
    fine=_field(engine,stack,w,gap,"refined")
    delta=abs(coarse["ohm"]-fine["ohm"])
    error=abs(fine["ohm"]-opt["target"])
    allowed=min(opt["tolerance"]/2,max_delta)
    return dict(status="pass" if error<=opt["tolerance"] and delta<=allowed else "fail",
                impedance_ohm=fine["ohm"],target_ohm=opt["target"],tolerance_ohm=opt["tolerance"],
                absolute_error_ohm=error,refinement_delta_ohm=delta,allowed_delta_ohm=allowed,
                coarse=coarse,refined=fine)


def _report(folder,result):
    path=Path(folder)
    path.mkdir(parents=True,exist_ok=True)
    (path/"impedance.json").write_text(json.dumps(result,indent=2,allow_nan=False)+"\n",encoding="utf-8")
    return result


def _measure(source,folder,config,opts,engine,stack,on_progress):
    board=pcb.LoadBoard(str(source))
    board.BuildConnectivity()
    launch=_positive(config.get("launch_mm",1.5),"launch_mm")
    delta=_positive(config.get("max_delta_ohm",2.0),"max_delta_ohm")
    measured=[]
    for i,opt in enumerate(opts,1):
        label="/".join(opt["nets"])
        if on_progress:
            on_progress("Reading saved copper",f"{label} · measuring the uniform section and connected reference plane")
        section=_section(board,stack,opt,launch)
        width,gap=section["width_mm"],section["gap_mm"]
        verdict=_assess(engine,stack,opt,width,gap,delta)
        im,_=_pixel_section(width,gap,stack["h"],stack["er"],stack["t"],stack["mask_mm"],stack["mask_er"],36,10)
        bitmap=f"line-{i}-refined.bmp"
        im.save(folder/bitmap)
        measured.append(dict(**section,**verdict,bitmap=bitmap))
        if on_progress:
            on_progress("Measured impedance",f"{label} · {verdict['impedance_ohm']:.3f} Ω · mesh change {verdict['refinement_delta_ohm']:.3f} Ω")
    passed=all(row["status"]=="pass" for row in measured)
    return dict(name="impedance",status="pass" if passed else "fail",engine="atlc 2D quasistatic",
                detail=f"{sum(r['status']=='pass' for r in measured)}/{len(measured)} uniform sections meet target and refinement limits",
                lines=measured,stackup=stack,solver=engine,solver_sha256=hashlib.sha256(Path(engine).read_bytes()).hexdigest(),
                scope="Uniform F.Cu section. Launches, connectors, vias, dielectric dispersion, copper roughness and manufacturing variation excluded. Rectangular conformal mask if present.")


def measure_impedance(board, output_dir, config, on_progress=None):
    folder=Path(output_dir).resolve()
    folder.mkdir(parents=True,exist_ok=True)
    try:
        source=Path(board).resolve(strict=True)
        result=_measure(source,folder,config,_options(config),_atlc(config),_stackup(source,config),on_progress)
    except (ValueError,OSError,IndexError,KeyError,TypeError,RuntimeError,subprocess.SubprocessError) as exc:
        result=dict(name="impedance",status="error",detail=str(exc))
    return _report(folder,result)


def tune_impedance(input_board, output_board, output_dir, config, cli=None, on_progress=None):
    """Publish a distinct PCB only after it passes native DRC and read-back field checks."""
    folder=Path(output_dir).resolve()
    folder.mkdir(parents=True,exist_ok=True)
    try:
        source=Path(input_board).resolve(strict=True)
        dest=Path(output_board).resolve()
        if source==dest or dest.exists() or dest.suffix!=".kicad_pcb":
            raise ValueError("Impedance output must be a new .kicad_pcb file distinct from its source")
        engine=_atlc(config)
        opts=_options(config)
        stack=_stackup(source,config)
        launch=_positive(config.get("launch_mm",1.5),"launch_mm")
        delta=_positive(config.get("max_delta_ohm",2.0),"max_delta_ohm")
        if cli is None:
            import sys
            cli=Path(sys.executable).with_name("kicad-cli.exe" if os.name=="nt" else "kicad-cli")
            if not cli.exists():
                cli=shutil.which("kicad-cli")
        if not cli:
            raise ValueError("kicad-cli required to verify routed candidates")
        sweeps=[]
        choices=[]
        for opt in opts:
            geometries=list(itertools.product(opt["widths"],opt["gaps"]))
            label="/".join(opt["nets"])
            if on_progress:
                on_progress("Solving impedance candidates",f"{label} · {len(geometries)} cross-sections for the {opt['target']:g} Ω target")
            def solve(g):
                return dict(width_mm=g[0],gap_mm=g[1],ohm=_field(engine,stack,*g,"search")["ohm"])
            with ThreadPoolExecutor(max_workers=min(4,len(geometries))) as pool:
                rows=list(pool.map(solve,geometries))
            rows.sort(key=lambda row:abs(row["ohm"]-opt["target"]))
            # Low-resolution estimates are only a search heuristic. Recheck the
            # closest eight on a tighter grid before selecting the expensive solves.
            shortlist=rows[:8]
            if on_progress:
                on_progress("Refining candidate mesh",f"{label} · checking {len(shortlist)} shortlisted cross-sections")
            def check(row):
                row["check_ohm"]=_field(engine,stack,row["width_mm"],row["gap_mm"],"check")["ohm"]
            with ThreadPoolExecutor(max_workers=min(3,len(shortlist))) as pool:
                list(pool.map(check,shortlist))
            shortlist.sort(key=lambda row:abs(row["check_ohm"]-opt["target"]))
            good=[]
            for row in shortlist:
                if abs(row["check_ohm"]-opt["target"])>opt["tolerance"]+delta:
                    continue
                checked=_assess(engine,stack,opt,row["width_mm"],row["gap_mm"],delta)
                row.update(refined_ohm=checked["impedance_ohm"],delta_ohm=checked["refinement_delta_ohm"],
                           status=checked["status"])
                if checked["status"]=="pass":
                    good.append(row)
                    if len(good)==2:
                        break
            good.sort(key=lambda row:abs(row["refined_ohm"]-opt["target"]))
            sweeps.append(dict(nets=opt["nets"],candidates=rows))
            if not good:
                return _report(folder,dict(name="impedance",status="fail",detail=f"No qualified dimensions for {opt['nets']}",sweeps=sweeps))
            choices.append(good)
        attempts=[]
        with tempfile.TemporaryDirectory(prefix="impedance-",dir=folder) as tmp:
            work=Path(tmp)/source.name
            route_board.stage_context(source,work.parent)
            shutil.copy2(source,work)
            for selected in itertools.islice(itertools.product(*choices),16):
                shutil.copy2(source,work)
                board=pcb.LoadBoard(str(work))
                for opt,row in zip(opts,selected):
                    _replace(board,_lanes(board,opt),row["width_mm"],row["gap_mm"],launch)
                route_board.refill(board)
                route_board.pcb_save(board,work)
                if on_progress:
                    on_progress("Checking tuned copper",f"Running KiCad DRC on candidate board {len(attempts)+1}")
                drc,opens=route_board.drc(cli,work)
                attempt=dict(dimensions=[(r["width_mm"],r["gap_mm"]) for r in selected],drc_findings=sum(drc.values()),opens=opens)
                attempts.append(attempt)
                if drc or opens:
                    continue
                try:
                    saved_stack=_stackup(work,config)
                    if saved_stack!=stack:
                        raise ValueError("The saved PCB stackup changed during routing")
                    result=_measure(work,folder,config,opts,engine,saved_stack,on_progress)
                except ValueError as exc:
                    attempt["geometry_issue"]=str(exc)
                    continue
                if result["status"]=="pass":
                    dest.parent.mkdir(parents=True,exist_ok=True)
                    with tempfile.TemporaryDirectory(dir=dest.parent) as staging:
                        staged=Path(staging)/dest.name
                        shutil.copy2(work,staged)
                        if os.name=="nt":
                            os.rename(staged,dest)
                        else:
                            os.link(staged,dest)
                    shutil.copy2(work.with_suffix(".drc.json"),folder/"impedance-drc.json")
                    result.update(sweeps=sweeps,attempts=attempts,output=str(dest))
                    return _report(folder,result)
            result=dict(name="impedance",status="fail",detail="No candidate passed geometry, field and DRC checks",sweeps=sweeps,attempts=attempts)
    except (ValueError,OSError,IndexError,KeyError,TypeError,RuntimeError,subprocess.SubprocessError) as exc:
        result=dict(name="impedance",status="error",detail=str(exc))
    return _report(folder,result)
