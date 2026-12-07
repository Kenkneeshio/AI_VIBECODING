"""Local pad-zone connections, plated through-via arrays and native copper verification."""
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import worker_process
import sys
import tempfile
import uuid


def _keys(config,allowed):
    extra=set(config)-set(allowed.split())
    if extra:
        raise ValueError(f"Unknown option(s): {sorted(extra)}")


def _number(value,label,positive=False):
    val=float(value)
    if not math.isfinite(val) or (positive and val<=0):
        raise ValueError(f"Invalid {label}")
    return val


def _int(value,label,low=0,high=100000):
    if type(value) is not int or not low<=value<=high:
        raise ValueError(f"{label} must be an integer in [{low},{high}]")
    return value


def _drc(path,cli):
    exe=cli or Path(sys.executable).with_name("kicad-cli.exe" if os.name=="nt" else "kicad-cli")
    if not Path(exe).is_file():
        exe=shutil.which(str(exe)) or shutil.which("kicad-cli")
    if not exe:
        raise ValueError("KiCad CLI required for native DRC")
    with tempfile.TemporaryDirectory(prefix="boardlab-via-drc-") as folder:
        filename=Path(folder)/"drc.json"
        proc=worker_process.run([str(exe),"pcb","drc","--format","json","--severity-all","--all-track-errors","-o",str(filename),str(path)],
                            capture_output=True,text=True,errors="replace",timeout=300)
        if proc.returncode or not filename.is_file():
            raise ValueError("KiCad DRC failed: "+(proc.stderr or proc.stdout)[-500:])
        data=json.loads(filename.read_text(encoding="utf-8"))
    return dict(errors=[r for r in data["violations"] if r.get("severity")=="error" or r.get("type")=="shorting_items"],
                unconnected=data["unconnected_items"])


def _signatures(report):
    from collections import Counter
    return Counter((kind,row["type"],tuple(sorted(item.get("uuid",item.get("description","")) for item in row["items"])))
                   for kind,rows in report.items() for row in rows)


def checked_edit(path,edit,verify,cli=None):
    """Stage a private board with its project/rules, refill, verify, and atomically promote."""
    import pcbnew as k

    path=Path(path).resolve(strict=True)
    if path.suffix!=".kicad_pcb":
        raise ValueError("Expected a saved KiCad PCB candidate")
    digest=hashlib.sha256(path.read_bytes()).digest()
    before=_drc(path,cli)
    attempt=os.getenv("BOARDLAB_GEOMETRY_ATTEMPT") or uuid.uuid4().hex
    scratch=path.with_name(f".{path.stem}-boardlab-{attempt}.kicad_pcb")
    temporary=[scratch]
    try:
        for suffix in (".kicad_pro",".kicad_dru"):
            src=path.with_suffix(suffix)
            if src.is_file():
                dst=scratch.with_suffix(suffix)
                shutil.copyfile(src,dst)
                temporary.append(dst)
        board=k.LoadBoard(str(path))
        info=edit(board)
        board.BuildConnectivity()
        if list(board.Zones()) and not k.ZONE_FILLER(board).Fill(board.Zones()):
            raise ValueError("KiCad could not complete the candidate's copper refill")
        board.BuildConnectivity()
        if not k.SaveBoard(str(scratch),board):
            raise ValueError("KiCad could not save the staged design")
        checked=verify(k.LoadBoard(str(scratch)))
        after=_drc(scratch,cli)
        new=_signatures(after)-_signatures(before)
        checked["drc"]={"baseline_errors":len(before["errors"]),"errors":len(after["errors"]),
                        "baseline_unconnected":len(before["unconnected"]),"unconnected":len(after["unconnected"]),
                        "new_violations":sum(new.values())}
        checked["edit"]=info
        if new or checked["status"]!="pass":
            checked.update(status="fail",saved=False)
            if new:
                checked["detail"]+=f" Native DRC found {sum(new.values())} new errors or opens."
                checked["drc"]["new_types"]=sorted({key[1] for key in new})
            return checked
        if hashlib.sha256(path.read_bytes()).digest()!=digest:
            raise ValueError("Candidate changed while edits were being checked")
        os.replace(scratch,path)
        checked["saved"]=True
        return checked
    finally:
        for item in temporary:
            item.unlink(missing_ok=True)


def _pads(board):
    values={}
    for fp in board.GetFootprints():
        for p in fp.Pads():
            values.setdefault(f"{fp.GetReference()}.{p.GetNumber()}",[]).append(p)
    return values


def _pad(pads,name):
    found=pads.get(name,[])
    if len(found)!=1:
        raise ValueError(f"Expected one physical pad named {name!r}, found {len(found)}")
    return found[0]


def _layer(board,name):
    lid=board.GetLayerID(name)
    if lid not in board.GetEnabledLayers().CuStack():
        raise ValueError(f"Missing enabled copper layer {name!r}")
    return lid


def _zone(board,net,layer,point,uid=None):
    zones=[z for z in board.Zones() if not z.GetIsRuleArea() and z.IsOnLayer(layer) and z.GetNetname()==net
           and z.Outline().Contains(point) and (uid is None or z.m_Uuid.AsString()==uid)]
    if len(zones)!=1:
        raise ValueError(f"Expected one existing {net} plane at ({point.x/1e6:g},{point.y/1e6:g}) mm on {board.GetLayerName(layer)}; found {len(zones)}")
    return zones[0]


def _point(x,y):
    import pcbnew as k
    return k.VECTOR2I(round(x),round(y))


def _radial(center,r,angle):
    return _point(center.x+r*math.cos(angle),center.y+r*math.sin(angle))


def _zone_contact(zone,lid,center,r_inner,r_outer):
    """Check continuous saved copper from the via annulus out into the same filled island."""
    if not zone.HasFilledPolysForLayer(lid):
        return None
    filled=zone.GetFilledPolysList(lid)
    for n in range(32):
        a=n*math.tau/32
        samples=[_radial(center,r,a) for r in (r_inner,(r_inner+r_outer)/2,r_outer,r_outer+20000)]
        for island in range(filled.OutlineCount()):
            if not zone.IsIsland(lid,island) and all(filled.Contains(p,island) for p in samples):
                return island
    return None


def _pad_connection(board,pads,spec,edit):
    import pcbnew as k

    _keys(spec,"pad net layer style thermal_gap_mm thermal_spoke_mm min_spokes zone_uuid")
    pad=_pad(pads,spec["pad"])
    lid=_layer(board,spec["layer"])
    net=spec["net"]
    if pad.GetNetname()!=net or not pad.IsOnLayer(lid):
        raise ValueError(f"{spec['pad']} is outside the requested net or layer")
    zone=_zone(board,net,lid,pad.GetPosition(),spec.get("zone_uuid"))
    # KiCad's persistent local pad override applies on every copper layer of this pad.
    other=[z for z in board.Zones() if not z.GetIsRuleArea() and z.GetNetname()==net and z.Outline().Contains(pad.GetPosition())
           and any(l!=lid and pad.IsOnLayer(l) and z.IsOnLayer(l) for l in board.GetEnabledLayers().CuStack())]
    if other:
        raise ValueError(f"Pad-wide override on {spec['pad']} would change another plane connection")
    styles={"solid":k.ZONE_CONNECTION_FULL,"thermal":k.ZONE_CONNECTION_THERMAL,"isolated":k.ZONE_CONNECTION_NONE}
    name=spec["style"]
    if name not in styles:
        raise ValueError("Pad style must be solid, thermal or isolated")
    if name!="thermal" and any(key in spec for key in ("min_spokes","thermal_gap_mm","thermal_spoke_mm")):
        raise ValueError("Spoke and gap settings apply to thermal connections")
    if name=="thermal":
        gap=k.FromMM(_number(spec["thermal_gap_mm"],"thermal gap",True))
        width=k.FromMM(_number(spec["thermal_spoke_mm"],"thermal spoke width",True))
        spokes=_int(spec.get("min_spokes",2),"min_spokes",1,16)
    else:
        gap=max(40000,zone.GetLocalClearance())
    if edit:
        if pad.IsLocked() or pad.GetParentFootprint().IsLocked():
            raise ValueError(f"Refusing to change the locked connection setting on {spec['pad']}")
        pad.SetLocalZoneConnection(styles[name])
        if name=="thermal":
            pad.SetThermalGap(gap)
            pad.SetLocalThermalSpokeWidthOverride(width)
        return spec["pad"]
    pos=pad.GetPosition()
    shape=pad.GetEffectiveShape(lid)
    box=shape.BBox()
    limit=math.hypot(box.GetWidth(),box.GetHeight())+200000
    # Probe outward from the perimeter of a centered regular pad. Nonconvex and
    # offset contact shapes need a bespoke connection criterion.
    if pad.GetShape() not in (k.PAD_SHAPE_RECT,k.PAD_SHAPE_CIRCLE,k.PAD_SHAPE_OVAL,k.PAD_SHAPE_ROUNDRECT) or not shape.Collide(pos):
        raise ValueError("Connection profile requires a centered rectangular, roundrect, circular or oval pad")
    hits=[]
    for i in range(180):
        angle=i*math.tau/180
        lo,hi=0.,limit
        for _ in range(19):
            mid=(lo+hi)/2
            if shape.Collide(_radial(pos,mid,angle)):
                lo=mid
            else:
                hi=mid
        hits.append(zone.HasFilledPolysForLayer(lid) and all(zone.HitTestFilledArea(lid,_radial(pos,lo+offset,angle))
                                                           for offset in (1000,max(2000,gap*.18),max(3000,gap*.45))))
    count=sum(hits)
    runs=sum(hit and not hits[i-1] for i,hit in enumerate(hits))
    match=pad.GetLocalZoneConnection()==styles[name]
    dims=name!="thermal" or (pad.GetThermalGap()==gap and pad.GetLocalSpokeWidthOverride()==width)
    geometry=(count>=len(hits)*.75 if name=="solid" else count==0 if name=="isolated" else runs>=spokes and count<len(hits)*.95)
    return dict(pad=spec["pad"],net=net,layer=spec["layer"],style=name,setting_matches=match,
                thermal_dimensions_match=dims,contact_fraction=count/len(hits),sampled_spokes=runs,
                passed=bool(match and dims and geometry))


def _config(cfg,variant):
    _keys(cfg,"connections arrays limits variants")
    arrays=cfg.get("arrays",[])
    if len({a["name"] for a in arrays})!=len(arrays):
        raise ValueError("Each array needs a unique name")
    overrides={}
    variants=cfg.get("variants",{})
    for name,changes in variants.items():
        if not name or not isinstance(changes,dict) or set(changes)-{a["name"] for a in arrays}:
            raise ValueError("Each named variant must map existing array names to geometry overrides")
        for options in changes.values():
            _keys(options,"rows columns pitch_x_mm pitch_y_mm")
    if variant is not None:
        if variant not in variants:
            raise ValueError(f"Unknown via variant {variant!r}")
        overrides=variants[variant]
    if not any(cfg.get(key) for key in ("connections","arrays","limits")):
        raise ValueError("Supply pad connections, via arrays or via count limits")
    return [a|overrides.get(a["name"],{}) for a in arrays]


def _array(board,pads,spec):
    import pcbnew as k
    _keys(spec,"name kind net anchor_pad anchor_pads plane_layer other_plane_layer plane_zone_uuid other_zone_uuid reference_pad other_reference_pad rows columns pitch_x_mm pitch_y_mm diameter_mm drill_mm offset_x_mm offset_y_mm rotation_deg min_vias max_vias min_pitch_mm max_pitch_mm max_radius_mm")
    kind=spec["kind"]
    if kind not in ("thermal","stitch"):
        raise ValueError("Only thermal and stitch arrays are supported")
    if ("anchor_pad" in spec)==("anchor_pads" in spec):
        raise ValueError("Supply either anchor_pad or anchor_pads")
    names=[spec["anchor_pad"]] if "anchor_pad" in spec else spec["anchor_pads"]
    if not isinstance(names,list) or not names or len(set(names))!=len(names):
        raise ValueError("Anchor pads must be distinct")
    anchors=[_pad(pads,name) for name in names]
    net=spec["net"]
    if not net or not board.FindNet(net):
        raise ValueError(f"Unknown via net {net!r}")
    layers=[(_layer(board,spec["plane_layer"]),spec.get("plane_zone_uuid"))]
    if kind=="stitch":
        layers.append((_layer(board,spec["other_plane_layer"]),spec.get("other_zone_uuid")))
        if layers[0][0]==layers[1][0]:
            raise ValueError("A stitching via must contact two distinct named plane layers")
    elif any(key in spec for key in ("other_plane_layer","other_zone_uuid","other_reference_pad")):
        raise ValueError("Thermal arrays use the outer pad and one destination plane")
    elif any(p.GetNetname()!=net or not p.IsOnLayer(k.F_Cu) for p in anchors) or layers[0][0]==k.F_Cu:
        raise ValueError("Thermal vias require same-net top-side anchor pads and another plane layer")
    nr,nc=(_int(spec[key],key,1,100) for key in ("rows","columns"))
    if nr*nc>1024:
        raise ValueError("Array limit is 1024 vias")
    lo=_int(spec.get("min_vias",1),"min_vias")
    hi=_int(spec.get("max_vias",1024),"max_vias",lo)
    min_pitch=_number(spec["min_pitch_mm"],"minimum spacing",True)
    max_pitch=_number(spec["max_pitch_mm"],"maximum spacing",True)
    max_radius=_number(spec["max_radius_mm"],"maximum array radius",True)
    dx,dy=(_number(spec[key],key,True) for key in ("pitch_x_mm","pitch_y_mm"))
    if not (min_pitch<=max_pitch and (nc==1 or min_pitch<=dx<=max_pitch) and (nr==1 or min_pitch<=dy<=max_pitch)):
        raise ValueError("Array pitch is outside the fixed spacing limits")
    dia,drill=(_number(spec[key],key,True) for key in ("diameter_mm","drill_mm"))
    if drill>=dia or (nc>1 and dx<=dia) or (nr>1 and dy<=dia):
        raise ValueError("Drill must fit inside each separate via land")
    ox,oy=(_number(spec.get(key,0),key) for key in ("offset_x_mm","offset_y_mm"))
    rot=math.radians(_number(spec.get("rotation_deg",0),"rotation"))
    center=_point(sum(p.GetPosition().x for p in anchors)/len(anchors),sum(p.GetPosition().y for p in anchors)/len(anchors))
    positions=[]
    for row in range(nr):
        for col in range(nc):
            x=(col-(nc-1)/2)*dx
            y=(row-(nr-1)/2)*dy
            xx=x*math.cos(rot)-y*math.sin(rot)+ox
            yy=x*math.sin(rot)+y*math.cos(rot)+oy
            if math.hypot(xx,yy)>max_radius+1e-8:
                raise ValueError("Via exceeds the maximum radius from the anchor centroid")
            p=_point(center.x+1e6*xx,center.y+1e6*yy)
            if kind=="thermal" and not any(all(pad.GetEffectiveShape(k.F_Cu).Collide(_radial(p,5e5*dia,n*math.tau/32))
                                              for n in range(32)) for pad in anchors):
                raise ValueError("Thermal via lands must fit inside a named thermal pad")
            planes=[(layer,_zone(board,net,layer,p,uid)) for layer,uid in layers]
            positions.append((p,planes))
    return positions,k.FromMM(dia),k.FromMM(drill),lo,hi


def _inventory(board):
    import pcbnew as k
    existing={}
    for item in board.GetTracks():
        if item.GetClass()=="PCB_VIA":
            via=item if isinstance(item,k.PCB_VIA) else k.Cast_to_PCB_VIA(item)
            pos=via.GetPosition()
            existing.setdefault((pos.x,pos.y),[]).append(via)
    return existing


def _evaluate(board,config,variant,edit=False):
    import pcbnew as k
    array_specs=_config(config,variant)
    pads=_pads(board)
    styles=config.get("connections",[])
    if len({s["pad"] for s in styles})!=len(styles):
        raise ValueError("Only one pad-wide connection override per named pad is allowed")
    connections=[_pad_connection(board,pads,s,edit) for s in styles]
    existing=_inventory(board)
    arrays=[]
    assigned={}
    claimed=set()
    added=0
    removed=0
    groups={g.GetName():g for g in board.Groups()} if edit else {}
    for spec in array_specs:
        positions,dia,drill,low,high=_array(board,pads,spec)
        anchor_names=spec.get("anchor_pads") or [spec["anchor_pad"]]
        anchor_ids=",".join(sorted(_pad(pads,name).m_Uuid.AsString() for name in anchor_names))
        group_name=f"BoardLab via array {spec['name']} {anchor_ids}"
        group=groups.get(group_name)
        if edit and group:
            from route_board import discard_copper
            desired={(p.x,p.y) for p,_ in positions}
            stale=[via for point,vias in existing.items() if point not in desired for via in vias
                   if via.GetParentGroup() and via.GetParentGroup().GetName()==group_name]
            for via in stale:
                if via.IsLocked() or group.IsLocked() or via.GetNetname()!=spec["net"] or any(
                    t.GetClass()!="PCB_VIA" for t in board.GetConnectivity().GetConnectedTracks(via)):
                    raise ValueError("An obsolete managed via is locked, reassigned or connected to routed tracks")
                group.RemoveItem(via)
                pos=via.GetPosition()
                existing[(pos.x,pos.y)].remove(via)
            discard_copper(board,stale)
            removed+=len(stale)
        rows=[]
        for p,planes in positions:
            key=(p.x,p.y)
            if key in claimed:
                raise ValueError("Two via arrays claim the same hole")
            claimed.add(key)
            found=existing.get(key,[])
            if len(found)>1:
                raise ValueError("A requested site contains stacked or coincident vias")
            via=found[0] if found else None
            if edit and not via:
                if group and group.IsLocked():
                    raise ValueError("A managed via group is locked")
                via=k.PCB_VIA(board)
                via.SetViaType(k.VIATYPE_THROUGH)
                via.SetLayerPair(k.F_Cu,k.B_Cu)
                via.SetWidth(k.F_Cu,dia)
                via.SetDrill(drill)
                via.SetPosition(p)
                via.SetNetCode(board.FindNet(spec["net"]).GetNetCode())
                board.Add(via)
                if group is None:
                    group=k.PCB_GROUP(board)
                    group.SetName(group_name)
                    board.Add(group)
                    groups[group_name]=group
                group.AddItem(via)
                added+=1
            shape_ok=bool(via and via.GetNetname()==spec["net"] and via.GetViaType()==k.VIATYPE_THROUGH
                          and all(via.GetWidth(l)==dia for l in board.GetEnabledLayers().CuStack())
                          and via.GetDrillValue()==drill)
            if edit:
                if not shape_ok:
                    raise ValueError("An existing via has another net, span, drill or diameter")
                continue
            contacts={}
            if shape_ok:
                for index,(lid,zone) in enumerate(planes):
                    component=_zone_contact(zone,lid,p,(drill+dia)/4,dia/2)
                    ref_name=spec.get("other_reference_pad" if index else "reference_pad")
                    reaches=None
                    if ref_name:
                        ref=_pad(pads,ref_name)
                        if ref.GetNetname()!=spec["net"] or not ref.IsOnLayer(lid):
                            raise ValueError(f"{ref_name} must be on the named net and plane layer")
                        reaches=False
                        if component is not None:
                            filled=zone.GetFilledPolysList(lid)
                            copper=k.SHAPE_POLY_SET()
                            copper.AddOutline(filled.COutline(component))
                            for hole in range(filled.HoleCount(component)):
                                copper.AddHole(filled.CHole(component,hole))
                            reaches=bool(copper.Collide(ref.GetEffectiveShape(lid)))
                    contacts[board.GetLayerName(lid)]=dict(zone_uuid=zone.m_Uuid.AsString(),filled_island=component,
                                                           reference_pad=ref_name,reaches_reference=reaches)
            good=bool(shape_ok and all(c["filled_island"] is not None and c["reaches_reference"] is not False
                                       for c in contacts.values()))
            if good:
                assigned[via.m_Uuid.AsString()]=spec["kind"]
            rows.append(dict(x_mm=k.ToMM(p.x),y_mm=k.ToMM(p.y),land_matches=shape_ok,contacts=contacts,
                             passed=good))
        count=sum(r["passed"] for r in rows)
        arrays.append(dict(name=spec["name"],kind=spec["kind"],net=spec["net"],sites=rows,contacts=count,
                           requested=len(positions),minimum=low,maximum=high,passed=count==len(positions) and low<=count<=high))
    if edit:
        return dict(added_vias=added,removed_managed_vias=removed,modified_pad_overrides=connections,variant=variant)
    board.BuildConnectivity()
    totals={}
    for vias in existing.values():
        for via in vias:
            net=via.GetNetname()
            where=totals.setdefault(net,dict(all=0,signal_transition=0,thermal=0,stitch=0,unclassified=0))
            role=assigned.get(via.m_Uuid.AsString())
            if role is None:
                route_layers={t.GetLayer() for t in board.GetConnectivity().GetConnectedTracks(via)
                              if t.GetClass() in ("PCB_TRACK","PCB_ARC") and t.GetNetname()==net}
                role="signal_transition" if len(route_layers)>=2 else "unclassified"
            where[role]+=1
            where["all"]+=1
    limits=[]
    for limit in config.get("limits",[]):
        _keys(limit,"net kind min max")
        kind=limit["kind"]
        if kind not in ("thermal","stitch","signal_transition","all","unclassified") or not board.FindNet(limit["net"]):
            raise ValueError("Unknown via count class or net")
        low=_int(limit["min"],"minimum via count")
        high=_int(limit["max"],"maximum via count",low)
        count=totals.get(limit["net"],{}).get(kind,0)
        limits.append(dict(**limit,actual=count,passed=low<=count<=high))
    passed=all(r["passed"] for r in arrays+connections+limits)
    details=[]
    if arrays:
        details.append(f"{sum(r['contacts'] for r in arrays)} of {sum(r['requested'] for r in arrays)} requested via sites contact their specified planes")
    if connections:
        details.append(f"{sum(r['passed'] for r in connections)} of {len(connections)} pad connection profiles pass")
    if limits:
        details.append(f"{sum(r['passed'] for r in limits)} of {len(limits)} via count limits pass")
    return dict(name="via_design",status="pass" if passed else "fail",variant=variant,arrays=arrays,connections=connections,
                counts=totals,limits=limits,detail=". ".join(details)+".")


def _apply_via_native(board_path,config,variant,cli,stage):
    try:
        result=checked_edit(board_path,lambda b:_evaluate(b,config,variant,True),lambda b:_evaluate(b,config,variant),cli)
        result["stage"]=stage
        return result
    except Exception as exc:
        return dict(name="via_design",status="error",saved=False,detail=str(exc))


def _check_via_native(board_path,config,variant,cli,stage):
    import pcbnew as k
    try:
        path=Path(board_path).resolve(strict=True)
        board=k.LoadBoard(str(path))
        result=_evaluate(board,config,variant)
        drc=_drc(path,cli)
        result["drc"]={"errors":len(drc["errors"]),"unconnected":len(drc["unconnected"])}
        result["stage"]=stage
        if drc["errors"] or (drc["unconnected"] and stage!="placement"):
            result["status"]="fail"
            result["detail"]+=" The saved board has DRC errors or unconnected items."
    except Exception as exc:
        result=dict(name="via_design",status="error",detail=str(exc))
    return result


def geometry_worker(task,board_path,config,variant=None,cli=None,stage="routing",gap=None):
    """Contain native PCB ABI failures and keep other candidate evaluations alive."""
    name="coupled_gap" if task=="gap" else "via_design"
    try:
        if stage not in ("auto","routing","verification","placement"):
            raise ValueError(f"Unsupported PCB stage {stage!r}")
        request=dict(task=task,board_path=str(Path(board_path).resolve(strict=True)),config=config,
                     variant=variant,cli=str(cli) if cli else None,stage=stage,gap=gap)
        with tempfile.TemporaryDirectory(prefix="boardlab-geometry-") as tmp:
            path=Path(tmp)/"request.json"
            out=Path(tmp)/"result.json"
            path.write_text(json.dumps(request,allow_nan=False),encoding="utf-8")
            board=Path(request["board_path"])
            for attempt in range(2):
                run_id=uuid.uuid4().hex
                scratch=board.with_name(f".{board.stem}-boardlab-{run_id}.kicad_pcb")
                env=dict(os.environ,BOARDLAB_GEOMETRY_ATTEMPT=run_id)
                try:
                    proc=worker_process.run([sys.executable,str(Path(__file__).resolve()),str(path),str(out)],
                                        env=env,capture_output=True,text=True,errors="replace",timeout=720)
                finally:
                    for ext in (".kicad_pcb",".kicad_pro",".kicad_dru",".kicad_prl"):
                        scratch.with_suffix(ext).unlink(missing_ok=True)
                if proc.returncode==0 and out.is_file():
                    return json.loads(out.read_text(encoding="utf-8"))
                if attempt:
                    raise RuntimeError(f"Native KiCad geometry worker exited {proc.returncode}: "+proc.stderr[-420:])
    except Exception as exc:
        return dict(name=name,status="error",saved=False,detail=str(exc))


def apply_via_design(board_path,config,on_progress=None,variant=None,cli=None,stage="routing"):
    if on_progress:
        on_progress("via_design","Editing and refilling a staged KiCad board")
    return geometry_worker("apply",board_path,config,variant,cli,stage)


def check_via_design(board_path,output_dir,config,on_progress=None,variant=None,cli=None,stage="routing"):
    if on_progress:
        on_progress("via_design","Checking saved fill, pad profiles, via counts and native DRC")
    result=geometry_worker("check",board_path,config,variant,cli,stage)
    out=Path(output_dir)
    out.mkdir(parents=True,exist_ok=True)
    (out/"via-design.json").write_text(json.dumps(result,indent=2,allow_nan=False),encoding="utf-8")
    return result


if __name__=="__main__":
    worker_process.prepare_kicad_worker()
    request=json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    if request["task"]=="gap":
        from coupled_gap import _apply_gap_native
        result=_apply_gap_native(request["board_path"],request["config"],request["gap"],request["cli"])
    else:
        native=_apply_via_native if request["task"]=="apply" else _check_via_native
        result=native(*(request[key] for key in ("board_path","config","variant","cli","stage")))
    Path(sys.argv[2]).write_text(json.dumps(result,allow_nan=False),encoding="utf-8")
    os._exit(0)
