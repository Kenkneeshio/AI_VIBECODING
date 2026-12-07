"""KiCad fabrication-floor checks and two-terminal SMT assembly balance."""
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

from manufacturing_common import candidate, drc, positive, write_json


def _fabrication(path, folder, cfg, timeout):
    floor = {key:positive(cfg[key],key) for key in ("min_track_mm","min_space_mm","min_drill_mm","min_annulus_mm")}
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp)
        local = work/path.name
        shutil.copy2(path,local)
        custom_rules = path.with_suffix(".kicad_dru")
        if custom_rules.is_file():
            shutil.copy2(custom_rules,work/custom_rules.name)
        project = path.with_suffix(".kicad_pro")
        data = json.loads(project.read_text(encoding="utf-8-sig")) if project.exists() else {}
        settings = data.setdefault("board",{}).setdefault("design_settings",{})
        rules = settings.setdefault("rules",{})
        for key,value in (("min_track_width",floor["min_track_mm"]),("min_clearance",floor["min_space_mm"]),
                          ("min_through_hole_diameter",floor["min_drill_mm"]),("min_microvia_drill",floor["min_drill_mm"]),
                          ("min_via_annular_width",floor["min_annulus_mm"])):
            rules[key] = max(float(rules.get(key,0)),value)
        checked = {"track_width","clearance","hole_size","via_diameter","annular_width","drill_out_of_range",
                   "microvia_drill_out_of_range","connection_width"}
        settings["drc_exclusions"] = []
        settings.setdefault("rule_severities",{}).update({k:"error" for k in checked})
        write_json(local.with_suffix(".kicad_pro"),data)
        report = drc(local,folder/"fabrication-drc.json",cfg.get("cli"),timeout)
        findings = [{k:v.get(k) for k in ("type","description","items")} for v in report["violations"] if v["type"] in checked]
    return floor,findings


def _window(board, pad, other, layer, reach, pitch):
    """Integrate actual neighboring same-net copper on the component-side layer."""
    import pcbnew as k
    pos, neighbor = pad.GetPosition(),other.GetPosition()
    box = pad.GetBoundingBox()
    box.Inflate(k.FromMM(reach))
    tracks=[]
    annuli=[]
    for t in board.GetTracks():
        if t.GetNetCode()!=pad.GetNetCode() or not t.IsOnLayer(layer):
            continue
        if t.GetClass()=="PCB_VIA":
            via=t if isinstance(t,k.PCB_VIA) else k.Cast_to_PCB_VIA(t)
            x,y=tuple(via.GetPosition())
            radius=via.GetWidth(layer)/2
            dx=max(box.GetLeft()-x,0,x-box.GetRight())
            dy=max(box.GetTop()-y,0,y-box.GetBottom())
            if dx*dx+dy*dy<=radius*radius and via.FlashLayer(layer):
                annuli.append((x,y,(via.GetDrillValue()/2)**2,radius**2))
        elif t.GetClass() in ("PCB_TRACK","PCB_ARC") and t.GetBoundingBox().Intersects(box):
            tracks.append(t)
    zones = [z for z in board.Zones() if not z.GetIsRuleArea() and z.GetNetCode()==pad.GetNetCode()
             and z.HasFilledPolysForLayer(layer) and z.GetBoundingBox().Intersects(box)]
    others = [p for f in board.GetFootprints() for p in f.Pads() if p.GetNetCode()==pad.GetNetCode()
              and p.IsOnLayer(layer) and p.m_Uuid.AsString()!=pad.m_Uuid.AsString() and p.GetBoundingBox().Intersects(box)]
    step = k.FromMM(pitch)
    hits, zone_hit = 0, False
    for x in range(box.GetLeft()+step//2,box.GetRight(),step):
        for y in range(box.GetTop()+step//2,box.GetBottom(),step):
            if (x-pos.x)**2+(y-pos.y)**2 > (x-neighbor.x)**2+(y-neighbor.y)**2:
                continue
            p = k.VECTOR2I(x,y)
            if pad.HitTest(p):
                continue
            zone = any(z.HitTestFilledArea(layer,p) for z in zones)
            ring=any(inner <= (x-vx)**2+(y-vy)**2 <= outer for vx,vy,inner,outer in annuli)
            if zone or ring or any(t.HitTest(p) for t in tracks) or any(o.HitTest(p) for o in others):
                hits += 1
                zone_hit |= zone
    return {"escape_copper_mm2":hits*pitch*pitch,"zone_seen":zone_hit,
            "nearby_vias":len(annuli)}


def _assembly(board, settings):
    import pcbnew as k
    if settings is None:
        return []
    refs = settings["refs"]
    if not isinstance(refs,list) or not refs or len(set(refs))!=len(refs):
        raise ValueError("Supply distinct two-terminal assembly refs")
    reach = positive(settings.get("lookahead_mm",1),"lookahead_mm")
    pitch = positive(settings.get("sampling_mm",0.05),"sampling_mm")
    if pitch > reach/8 or reach/pitch > 160:
        raise ValueError("Choose between 8 and 160 sample intervals per lookahead")
    limit = positive(settings.get("max_imbalance",0.25),"max_imbalance")
    if limit >= 1:
        raise ValueError("max_imbalance must be below 1")
    fprints = {f.GetReference():f for f in board.GetFootprints()}
    result = []
    for ref in refs:
        f = fprints.get(ref)
        if f is None or f.IsDNP():
            raise ValueError(f"Expected an assembled two-terminal footprint at {ref}")
        layer = f.GetLayer()
        paste = k.F_Paste if layer==k.F_Cu else k.B_Paste
        pads = sorted(f.Pads(),key=lambda p:p.GetNumber())
        if (layer not in (k.F_Cu,k.B_Cu) or len(pads)!=2 or any(p.GetAttribute()!=k.PAD_ATTRIB_SMD
                or not p.IsOnLayer(layer) or p.GetShape(layer) not in
                (k.PAD_SHAPE_RECT,k.PAD_SHAPE_ROUNDRECT,k.PAD_SHAPE_OVAL,k.PAD_SHAPE_CIRCLE) for p in pads)
                or any(g.IsOnLayer(paste) for g in f.GraphicalItems())):
            raise ValueError(f"{ref} requires two standard SMT pads and pad-defined paste apertures")
        records = []
        for i,p in enumerate(pads):
            measurement = _window(board,p,pads[1-i],layer,reach,pitch)
            size = p.GetSize(layer)
            copper_area = abs(p.GetEffectivePolygon(layer).Area())/1e12
            margin = p.GetSolderPasteMargin(layer)
            dims = max(0,k.ToMM(size.x+2*margin.x)),max(0,k.ToMM(size.y+2*margin.y))
            # For simple pad apertures, apply the native paste margin along both axes.
            paste_area = dims[0]*dims[1]*copper_area/(k.ToMM(size.x)*k.ToMM(size.y)) if p.IsOnLayer(paste) else 0
            measurement.update(pad=p.GetNumber(),pad_area_mm2=copper_area,paste_area_estimate_mm2=paste_area)
            records.append(measurement)
        def difference(key):
            a,b = (p[key] for p in records)
            return abs(a-b)/max(a,b) if max(a,b) else 0
        balances = {key:difference(key) for key in ("escape_copper_mm2","pad_area_mm2","paste_area_estimate_mm2")}
        issues = [key for key,value in balances.items() if value>limit]
        if min(p["paste_area_estimate_mm2"] for p in records)<=0: issues.append("missing_paste")
        if records[0]["nearby_vias"]!=records[1]["nearby_vias"]: issues.append("unequal_nearby_vias")
        result.append(dict(ref=ref,pads=records,imbalance=balances,issues=issues,limit=limit,
                           sampling_mm=pitch,lookahead_mm=reach))
    return result


def run_dfm(board_path, output_dir, config, timeout=120):
    if config is False or config is None:
        return dict(name="dfm",status="skipped",detail="No manufacturing profile configured")
    try:
        import pcbnew as k
        if not str(config["profile_source"]).strip():
            raise ValueError("Describe the origin of fabrication and assembly thresholds")
        folder = Path(output_dir).resolve()/"dfm"
        folder.mkdir(parents=True,exist_ok=True)
        source = Path(board_path).resolve(strict=True)
        board = k.LoadBoard(str(source))
        floors,findings = _fabrication(source,folder,config,timeout)
        assembly = _assembly(board,config.get("tombstone"))
        all_findings = findings+[dict(type="tombstone_balance",ref=c["ref"],issues=c["issues"]) for c in assembly if c["issues"]]
        count = len(all_findings)
        result = dict(name="dfm",status="fail" if count else "pass",finding_count=count,
                      detail=f"{len(findings)} fabrication findings, {sum(bool(c['issues']) for c in assembly)} assembly balance findings.",
                      profile_source=config["profile_source"],floor_mm=floors,fabrication=findings,assembly=assembly,findings=all_findings,
                      scope="KiCad copper clearance, track, via annulus and drill rules on saved geometry. Assembly "
                            "screens pad and estimated stencil aperture balance plus sampled component-side same-net copper. "
                            "It does not predict reflow yield or account for alloy, oven temperatures or placement offsets.")
        write_json(folder/"dfm.json",result)
        return result
    except (ValueError,TypeError,KeyError,OSError,RuntimeError,AttributeError,subprocess.SubprocessError) as exc:
        return dict(name="dfm",status="error",detail=str(exc))


def _balance_escapes(board, config, before):
    import pcbnew as k
    options = config.get("tombstone") or {}
    allowed = set(options.get("repair_refs",[]))
    max_length = positive(options.get("max_repair_length_mm",3),"max_repair_length_mm")
    changes = []
    for case in before["assembly"]:
        if (case["ref"] not in allowed or case["issues"]!=["escape_copper_mm2"] or
                any(p["zone_seen"] or p["nearby_vias"] for p in case["pads"])):
            continue
        fp = next(f for f in board.GetFootprints() if f.GetReference()==case["ref"])
        tracks = []
        for pad in sorted(fp.Pads(),key=lambda p:p.GetNumber()):
            hits = [t for t in board.GetTracks() if t.GetClass()=="PCB_TRACK" and t.GetNetCode()==pad.GetNetCode()
                    and t.GetLayer()==fp.GetLayer() and pad.GetPosition() in (t.GetStart(),t.GetEnd())]
            if len(hits)==1 and not hits[0].IsLocked() and k.ToMM(hits[0].GetLength())<=max_length:
                tracks.append(hits[0])
        if len(tracks)!=2 or tracks[0].GetWidth()==tracks[1].GetWidth():
            continue
        narrow,wide = sorted(tracks,key=lambda t:t.GetWidth())
        changes.append(dict(ref=case["ref"],net=narrow.GetNetname(),uuid=narrow.m_Uuid.AsString(),
                            old_width_mm=k.ToMM(narrow.GetWidth()),new_width_mm=k.ToMM(wide.GetWidth())))
        narrow.SetWidth(wide.GetWidth())
    return changes


def apply_dfm_fixes(input_board, output_board, output_dir, config, cli=None):
    return candidate("dfm",input_board,output_board,output_dir,config,cli,run_dfm,_balance_escapes)
