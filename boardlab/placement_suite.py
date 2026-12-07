"""Bounded placement exploration on a private KiCad PCB, with native lock checks."""
import itertools
import math
import os
from pathlib import Path
import shutil
import sys
import tempfile

import pcbnew as pcb
import route_board as rt


def _value(value):
    if type(value) not in (int,float) or not math.isfinite(value):
        raise ValueError("Placement values must be finite numbers")
    return float(value)


def _position(fp):
    return (round(pcb.ToMM(fp.GetPosition().x),6),round(pcb.ToMM(fp.GetPosition().y),6),
            round(fp.GetOrientationDegrees()%360,6)%360)


def _parts(board):
    items=list(board.GetFootprints())
    by_ref={fp.GetReference():fp for fp in items}
    if len(items)!=len(by_ref):
        raise ValueError("Placement requires unique footprint references")
    return by_ref


def _options(board,config):
    if not isinstance(config,dict) or set(config)-{"movable","locked"}:
        raise ValueError("Placement accepts movable and locked")
    refs=_parts(board)
    locked=config.get("locked",[])
    if not isinstance(locked,list) or not all(isinstance(ref,str) and ref in refs for ref in locked):
        raise ValueError("locked must name existing footprints")
    movable=config.get("movable",{})
    if not isinstance(movable,dict):
        raise ValueError("movable must map footprint references to positions or a window")
    positions={}
    for ref,rule in sorted(movable.items()):
        if ref not in refs or not isinstance(rule,dict) or set(rule)-{"positions_mm","window_mm","step_mm","rotations_deg"}:
            raise ValueError(f"Invalid placement rule for {ref}")
        if refs[ref].IsLocked() or ref in locked:
            raise ValueError(f"{ref} is locked")
        if ("positions_mm" in rule)==("window_mm" in rule):
            raise ValueError("Specify positions_mm or window_mm")
        if "positions_mm" in rule:
            points=rule["positions_mm"]
            if "step_mm" in rule or not isinstance(points,list) or not 1<=len(points)<=256:
                raise ValueError("Supply 1 to 256 surveyed positions")
            if not all(isinstance(p,list) and len(p)==2 for p in points):
                raise ValueError("positions_mm contains an invalid XY pair")
            points=[tuple(_value(v) for v in p) for p in points]
        else:
            window=rule["window_mm"]
            if not isinstance(window,list) or len(window)!=4:
                raise ValueError("window_mm must be [xmin,ymin,xmax,ymax] in board mm")
            x,y,xmax,ymax=map(_value,window)
            step=_value(rule.get("step_mm"))
            if xmax<x or ymax<y or step<.000001:
                raise ValueError("Invalid placement window or step")
            nx=1+math.floor((xmax-x)/step+1e-9)
            ny=1+math.floor((ymax-y)/step+1e-9)
            if nx*ny>256:
                raise ValueError("Placement window exceeds 256 points")
            points=[(x+i*step,y+j*step) for i in range(nx) for j in range(ny)]
        rotations=rule.get("rotations_deg",[_position(refs[ref])[2]])
        if not isinstance(rotations,list) or not 1<=len(rotations)<=16 or len(rotations)*len(points)>256:
            raise ValueError("Each movable footprint supports at most 256 position/rotation combinations")
        angles=[round(_value(a)%360,6)%360 for a in rotations]
        if any(abs(v)>2147.48 for p in points for v in p):
            raise ValueError("Placement coordinate exceeds KiCad's internal range")
        positions[ref]=sorted({(round(x,6),round(y,6),a) for (x,y),a in itertools.product(points,angles)})
    if sum(map(len,positions.values()))>1024:
        raise ValueError("Placement request exceeds 1024 candidates")
    return refs,positions


def placement_options(board_path,config):
    try:
        board=pcb.LoadBoard(str(Path(board_path).resolve(strict=True)))
        refs,options=_options(board,config)
        moves=[dict(ref=ref,x_mm=x,y_mm=y,rotation_deg=a) for ref,states in options.items()
               for x,y,a in states if (x,y,a)!=_position(refs[ref])]
        return dict(status="pass",detail=f"{len(moves)} bounded position and rotation candidates",moves=moves)
    except (ValueError,KeyError,TypeError,RuntimeError,OSError) as e:
        return dict(status="error",detail=str(e),moves=[])


def _ground_overlap(board,pad):
    for zone in board.Zones():
        if zone.GetIsRuleArea() or zone.GetNetCode()!=pad.GetNetCode():
            continue
        for layer in zone.GetLayerSet().Seq():
            if not pcb.IsCopperLayer(layer) or not pad.IsOnLayer(layer) or not zone.HasFilledPolysForLayer(layer):
                continue
            shape=pcb.SHAPE_POLY_SET()
            pad.TransformShapeToPolygon(shape,layer,0,1000,pcb.ERROR_INSIDE)
            overlap=pcb.SHAPE_POLY_SET()
            overlap.BooleanIntersection(shape,zone.GetFilledPolysList(layer))
            if overlap.Area()>0:
                return True
    return False


def _touching(board,pad):
    # GetConnectedTracks is KiCad's direct electrical contact query. A remote
    # rail/branch is deliberately excluded from this local connection set.
    return list(board.GetConnectivity().GetConnectedTracks(pad))


def _verify_locks(original,candidate):
    actual={t.m_Uuid.AsString():t for t in candidate.GetTracks()}
    for t in original.GetTracks():
        if t.IsLocked():
            other=actual.get(t.m_Uuid.AsString())
            if other is None or not other.IsLocked() or rt.geometry_key(t)!=rt.geometry_key(other):
                raise ValueError("Locked copper was moved, changed or removed")
    def zone_geometry(z):
        poly=z.Outline()
        rings=[]
        for i in range(poly.OutlineCount()):
            for ring in [poly.COutline(i),*[poly.CHole(i,j) for j in range(poly.HoleCount(i))]]:
                rings.append(tuple(tuple(ring.CPoint(k)) for k in range(ring.PointCount())))
        return z.GetNetname(),tuple(z.GetLayerSet().Seq()),z.GetIsRuleArea(),tuple(rings)
    zones={z.m_Uuid.AsString():z for z in candidate.Zones()}
    for z in original.Zones():
        if z.IsLocked():
            other=zones.get(z.m_Uuid.AsString())
            if other is None or not other.IsLocked() or zone_geometry(z)!=zone_geometry(other):
                raise ValueError("Locked zone outline, net, layer or rule-area setting changed")


def check_placement(input_board,candidate_board,config,*,allowed_additions=()):
    try:
        original=pcb.LoadBoard(str(Path(input_board).resolve(strict=True)))
        original.BuildConnectivity()
        candidate=pcb.LoadBoard(str(Path(candidate_board).resolve(strict=True)))
        refs,options=_options(original,config)
        after=_parts(candidate)
        if not isinstance(allowed_additions,(tuple,list,set)) or not all(isinstance(ref,str) for ref in allowed_additions):
            raise ValueError("allowed_additions must list board-only footprint references")
        additions=set(after)-set(refs)
        if (set(refs)-set(after) or additions-set(allowed_additions) or
                any(not (after[ref].GetAttributes() & pcb.FP_BOARD_ONLY) for ref in additions)):
            raise ValueError("Candidate changed footprint references")
        moved=[]
        for ref,fp in refs.items():
            other=after[ref]
            if fp.m_Uuid.AsString()!=other.m_Uuid.AsString() or fp.GetLayer()!=other.GetLayer() or fp.IsLocked()!=other.IsLocked():
                raise ValueError(f"{ref} identity, side or native lock changed")
            state=_position(other)
            if _position(fp)==state:
                continue
            if state not in options.get(ref,[]):
                raise ValueError(f"{ref} moved outside authorized positions or rotations")
            if any(t.IsLocked() for p in fp.Pads() for t in _touching(original,p)):
                raise ValueError(f"{ref} has a pad attached to locked copper")
            moved.append(dict(ref=ref,x_mm=state[0],y_mm=state[1],rotation_deg=state[2]))
        _verify_locks(original,candidate)
        return dict(name="placement",status="pass",detail=f"{len(moved)} permitted footprint changes",moves=moved,added=sorted(additions))
    except (ValueError,KeyError,TypeError,RuntimeError,OSError) as e:
        return dict(name="placement",status="fail",detail=str(e))


def _move(board,fp,state):
    old={p.m_Uuid.AsString():(p,tuple(p.GetPosition()),_touching(board,p),_ground_overlap(board,p)) for p in fp.Pads()}
    groups=rt.by_net(board)
    remove={}
    splice=[]
    affected=set()
    planes=[]
    for p,point,touch,poured in old.values():
        if p.GetNetCode()<=0:
            continue
        net=p.GetNetname()
        if any(t.IsLocked() for t in touch):
            raise ValueError(f"{fp.GetReference()}.{p.GetNumber()} touches locked copper")
        prior=rt.tracks_in(board,net)
        if prior and rt.simple_two_terminal(prior,groups[net]):
            if any(t.IsLocked() for t in prior):
                raise ValueError(f"{net} has locked copper on its pad-to-pad path")
            if poured:
                planes.append(p)
            remove.update((t.m_Uuid.AsString(),t) for t in prior)
            affected.add(net)
        elif touch:
            for t in touch:
                if t.GetClass()!="PCB_TRACK" or point not in (tuple(t.GetStart()),tuple(t.GetEnd())):
                    raise ValueError(f"{net}: a via, arc or off-center branch at the moving pad needs manual escape routing")
                splice.append((p,t,tuple(t.GetStart())==point))
            affected.add(net)
        elif poured:
            planes.append(p)
        elif len(groups[net])>1:
            affected.add(net)
    fp.SetOrientation(pcb.EDA_ANGLE(state[2],pcb.DEGREES_T))
    fp.SetPosition(rt.vec(state[:2]))
    rt.discard_copper(board,remove.values())
    for p,t,start in splice:
        if start:
            t.SetStart(p.GetPosition())
        else:
            t.SetEnd(p.GetPosition())
        if t.GetStart()==t.GetEnd():
            raise ValueError("Placement collapses an existing branch segment")
    rt.refill(board)
    if any(not _ground_overlap(board,p) for p in planes):
        raise ValueError("Placement disconnects a previously plane-attached pad")
    outline=pcb.SHAPE_POLY_SET()
    if not board.GetBoardPolygonOutlines(outline) or not outline.OutlineCount():
        raise ValueError("An enclosed Edge.Cuts outline is required for placement")
    for p in fp.Pads():
        for layer in (pcb.F_Cu,pcb.B_Cu):
            if p.IsOnLayer(layer):
                copper=pcb.SHAPE_POLY_SET()
                p.TransformShapeToPolygon(copper,layer,0,1000,pcb.ERROR_OUTSIDE)
                outside=pcb.SHAPE_POLY_SET()
                outside.BooleanSubtract(copper,outline)
                if outside.Area()>0:
                    raise ValueError("A moved pad is outside the board outline")
    return sorted(affected)


def apply_placement(board_path,config,move):
    """Replace only a private candidate PCB. The caller routes affected_nets."""
    try:
        if not isinstance(move,dict) or set(move)!={"ref","x_mm","y_mm","rotation_deg"}:
            raise ValueError("Move requires ref, x_mm, y_mm and rotation_deg")
        path=Path(board_path).resolve(strict=True)
        cli=Path(sys.executable).with_name("kicad-cli.exe" if os.name=="nt" else "kicad-cli")
        with tempfile.TemporaryDirectory(dir=path.parent,prefix="placement-") as tmp:
            work=Path(tmp)/path.name
            rt.stage_context(path,work.parent)
            shutil.copy2(path,work)
            board=pcb.LoadBoard(str(work))
            board.BuildConnectivity()
            refs,options=_options(board,config)
            ref=move["ref"]
            state=(round(_value(move["x_mm"]),6),round(_value(move["y_mm"]),6),round(_value(move["rotation_deg"])%360,6)%360)
            if state not in options.get(ref,[]) or state==_position(refs[ref]):
                raise ValueError(f"{ref} is locked, stationary or outside its placement options")
            before,prior_opens=rt.drc(cli,work)
            affected=_move(board,refs[ref],state)
            rt.pcb_save(board,work)
            after,opens=rt.drc(cli,work)
            if after-before:
                raise ValueError("Placement introduced KiCad DRC findings: "+", ".join(sorted({k[0] for k in after-before})))
            verify=check_placement(path,work,config)
            if verify["status"]!="pass":
                raise ValueError(verify["detail"])
            if opens>prior_opens and not affected:
                raise ValueError("Placement introduced an open without a routable affected net")
            os.replace(work,path)
        return dict(status="pass",detail=f"Placed {ref} at ({state[0]:g}, {state[1]:g}) mm and {state[2]:g}°",
                    move=move,affected_nets=affected,remaining_opens=opens,input_opens=prior_opens)
    except (ValueError,KeyError,TypeError,RuntimeError,OSError) as e:
        return dict(status="fail",detail=str(e),affected_nets=[])
