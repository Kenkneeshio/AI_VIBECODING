"""Check accessible production probe lands and add approved on-net testpoints."""
import fnmatch
import math
import os
from pathlib import Path
import re

from manufacturing_common import candidate, positive, write_json


def _assignment(nets, lands, min_pitch):
    candidates = {n:[p for p in lands if p["net"]==n and not p["reasons"]] for n in nets}
    order = sorted(nets,key=lambda n:len(candidates[n]))
    best = []
    visits = 0
    def search(index, selected):
        nonlocal best,visits
        if len(selected)>len(best):
            best = selected.copy()
        if index==len(order) or len(selected)+len(order)-index<=len(best):
            return
        visits += 1
        if visits > 150000:
            raise ValueError("Fixture pitch assignment exceeds 150000 trials; narrow the eligible pad references")
        for land in candidates[order[index]]:
            if all(math.dist(p["xy_mm"],land["xy_mm"])+1e-9>=min_pitch for p in selected):
                search(index+1,selected+[land])
                if len(best)==len(nets):
                    return
        search(index+1,selected)
    search(0,[])
    return best


def _measure(board,cfg):
    import pcbnew as k
    from ground_bond_scan import pad_islands
    if not isinstance(cfg["fixture_source"],str) or not cfg["fixture_source"].strip():
        raise ValueError("Describe the source of the production fixture constraints")
    nets = cfg["required_nets"]
    if not isinstance(nets,list) or not nets or len(nets)!=len(set(nets)) or any(not n for n in nets):
        raise ValueError("Supply a nonempty list of distinct required nets")
    existing = {p.GetNetname() for f in board.GetFootprints() for p in f.Pads()}
    if missing := set(nets)-existing:
        raise ValueError(f"Required nets absent from board pads: {sorted(missing)}")
    side = cfg["side"]
    if side not in {"F.Cu","B.Cu"}:
        raise ValueError("Probe side must be F.Cu or B.Cu")
    layer = board.GetLayerID(side)
    mask = k.F_Mask if layer==k.F_Cu else k.B_Mask
    min_land = positive(cfg["min_land_mm"],"min_land_mm")
    pitch = positive(cfg["min_pitch_mm"],"min_pitch_mm")
    clearance = float(cfg.get("probe_body_clearance_mm",0.0))
    if clearance<0 or not math.isfinite(clearance):
        raise ValueError("Invalid probe_body_clearance_mm")
    refs = cfg.get("probe_refs",[])
    if not isinstance(refs,list):
        raise ValueError("probe_refs must be a list of approved open contact reference patterns")
    fprints = list(board.GetFootprints())
    copper_islands = pad_islands(board,nets)
    terminals = {n:[] for n in nets}
    for fp in fprints:
        for pad in fp.Pads():
            if pad.GetNetname() in terminals and pad.GetAttribute()!=k.PAD_ATTRIB_NPTH:
                terminals[pad.GetNetname()].append((pad.m_Uuid.AsString(),str(fp.GetFPID().GetLibNickname())!="TestPoint"))
    obstacles = []
    for f in fprints:
        if f.IsDNP():
            continue
        identifier = str(f.GetFPID().GetLibNickname())
        if identifier=="TestPoint":
            continue
        f.BuildCourtyardCaches()
        zone = f.GetCourtyard(layer)
        if zone.OutlineCount():
            obstacles.append((f,zone))
        elif f.GetLayer()==layer:
            obstacles.append((f,None))
    lands = []
    for f in fprints:
        ref = f.GetReference()
        if str(f.GetFPID().GetLibNickname())!="TestPoint" and not any(fnmatch.fnmatchcase(ref,r) for r in refs):
            continue
        for p in f.Pads():
            if p.GetNetname() not in nets:
                continue
            pos = p.GetPosition()
            reasons = []
            if not p.IsOnLayer(layer) or not p.IsOnLayer(mask): reasons.append("wrong side or no mask opening")
            if p.GetAttribute()!=k.PAD_ATTRIB_SMD or p.GetShape(layer) not in (
                    k.PAD_SHAPE_RECT,k.PAD_SHAPE_CIRCLE,k.PAD_SHAPE_OVAL,k.PAD_SHAPE_ROUNDRECT):
                reasons.append("center-probe model needs an undrilled standard land")
            size = p.GetSize(layer)
            copper = k.ToMM(min(size.x,size.y))
            expansion = k.ToMM(p.GetSolderMaskExpansion(layer))
            exposed = max(0,min(copper,copper+2*expansion))
            if exposed+1e-9<min_land: reasons.append("exposed copper below minimum diameter")
            uid = p.m_Uuid.AsString()
            island = copper_islands.get(uid,set())
            peers = [(other,component) for other,component in terminals[p.GetNetname()] if other!=uid]
            functional = [other for other,component in peers if component] or [other for other,_ in peers]
            if len(island)!=1 or not functional or any(not island.intersection(copper_islands.get(other,set())) for other in functional):
                reasons.append("probe land lacks continuous copper to the required net terminals")
            keepout = k.SHAPE_CIRCLE(pos,k.FromMM(max(clearance,1e-5)))
            for other,zone in obstacles:
                if other.GetReference()==ref:
                    continue
                blocked = zone.Collide(keepout) if zone else other.GetBoundingBox(False,False).GetInflated(
                    k.FromMM(clearance)).Contains(pos)
                if blocked:
                    reasons.append("under or near "+other.GetReference())
                    break
            lands.append(dict(pad=ref+"."+p.GetNumber(),net=p.GetNetname(),side=side,
                              xy_mm=[k.ToMM(pos.x),k.ToMM(pos.y)],exposed_diameter_mm=exposed,reasons=reasons))
    selected = _assignment(nets,lands,pitch)
    missing = [n for n in nets if not any(s["net"]==n for s in selected)]
    return dict(name="dft",status="fail" if missing else "pass",finding_count=len(missing),
                detail=f"{len(selected)}/{len(nets)} required nets have simultaneous {side} probe access.",
                missing_nets=missing,selected=selected,lands=lands,fixture_source=cfg["fixture_source"],
                findings=[dict(type="missing_probe_access",net=n) for n in missing],
                min_land_mm=min_land,min_pitch_mm=pitch,side=side,
                scope="One centered bed-of-nails probe per required net. Checks copper-island connectivity to component terminals, external copper, solder mask opening, "
                      "named exposed contacts, spacing and component courtyards on the chosen side. "
                      "Fixture mechanics, probe force, connector lids and successful electrical contact require physical verification.")


def run_dft(board_path, output_dir, config, timeout=120):
    if config is False or config is None:
        return dict(name="dft",status="skipped",detail="No production probe fixture configured")
    try:
        import pcbnew as k
        result = _measure(k.LoadBoard(str(Path(board_path).resolve(strict=True))),config)
        write_json(Path(output_dir)/"dft"/"dft.json",result)
        return result
    except (OSError,ValueError,TypeError,KeyError,RuntimeError,AttributeError) as exc:
        return dict(name="dft",status="error",detail=str(exc))


def _add_lands(board,cfg,before):
    import pcbnew as k
    library_paths = [Path(p) for key,p in os.environ.items() if re.fullmatch(r"KICAD\d+_FOOTPRINT_DIR",key)]
    library_paths.extend(p/"share/kicad/footprints" for p in Path(k.__file__).resolve().parents)
    lib = next((p/"TestPoint.pretty" for p in library_paths if (p/"TestPoint.pretty").is_dir()),None)
    if lib is None:
        raise ValueError("KiCad TestPoint footprint library unavailable")
    sites = cfg.get("repairs",[])
    refs = {f.GetReference() for f in board.GetFootprints()}
    layer = board.GetLayerID(cfg["side"])
    missing = set(before["missing_nets"])
    changes = []
    for site in sites:
        net = site["net"]
        if net not in missing:
            continue
        ref = site["reference"]
        if not isinstance(ref,str) or not re.fullmatch("[A-Za-z]+[0-9]+",ref) or ref in refs:
            raise ValueError(f"Duplicate or invalid board-only testpoint reference {ref}")
        land = positive(site["land_mm"],"land_mm")
        if land < cfg["min_land_mm"]:
            continue
        pos = k.VECTOR2I(k.FromMM(float(site["x_mm"])),k.FromMM(float(site["y_mm"])))
        on_track = any(t.GetNetname()==net and t.GetClass() in ("PCB_TRACK","PCB_ARC")
                       and t.GetLayer()==layer and t.HitTest(pos) for t in board.GetTracks())
        on_fill = any(z.GetNetname()==net and not z.GetIsRuleArea() and z.HasFilledPolysForLayer(layer)
                      and z.HitTestFilledArea(layer,pos) for z in board.Zones())
        if not on_track and not on_fill:
            continue
        shape = next((f.stem for f in lib.glob("TestPoint_Pad_D*mm.kicad_mod")
                      if (m:=re.fullmatch(r"TestPoint_Pad_D([0-9.]+)mm",f.stem)) and math.isclose(float(m[1]),land)),None)
        if not shape:
            raise ValueError(f"No genuine KiCad round testpoint footprint for {land:g} mm")
        fp = k.FootprintLoad(str(lib),shape)
        fp.SetFPID(k.LIB_ID("TestPoint",shape))
        fp.SetReference(ref)
        fp.SetValue("TestPoint")
        fp.SetAttributes(fp.GetAttributes()|k.FP_BOARD_ONLY|k.FP_EXCLUDE_FROM_BOM|k.FP_EXCLUDE_FROM_POS_FILES)
        fp.SetPosition(pos)
        if layer==k.B_Cu:
            fp.Flip(pos,k.FLIP_DIRECTION_LEFT_RIGHT)
        board.Add(fp)
        pad = next(iter(fp.Pads()))
        pad.SetNet(board.FindNet(net))
        attempt = _measure(board,cfg)
        if net in attempt["missing_nets"] or attempt["finding_count"] >= len(missing):
            board.Remove(fp)
            continue
        refs.add(ref)
        missing = set(attempt["missing_nets"])
        changes.append(dict(reference=ref,net=net,library="TestPoint:"+shape,land_mm=land,side=cfg["side"],
                            xy_mm=[site["x_mm"],site["y_mm"]]))
    return changes


def apply_dft_fixes(input_board, output_board, output_dir, config, cli=None):
    return candidate("dft",input_board,output_board,output_dir,config,cli,run_dft,_add_lands)
