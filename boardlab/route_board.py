"""KiCad 9 board routing worker. Execute with the Python interpreter bundled with KiCad."""
import argparse
from collections import Counter, defaultdict
import itertools
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import worker_process
import sys
import tempfile

if __name__ == "__main__":
    worker_process.prepare_kicad_worker()

import pcbnew as pcb


def number(value, name, minimum=0):
    if type(value) not in (int, float) or not math.isfinite(value) or value < minimum:
        raise ValueError(f"{name} must be a finite number >= {minimum}")
    return value


def check_rules(rules):
    if not isinstance(rules, dict):
        raise ValueError("Routing rules must be an object")
    allowed = {"backend", "nets", "layers", "fillet_radius_mm", "detour_mm", "max_trials",
               "java", "freerouting_jar", "timeout_s", "max_passes", "optimize_existing","only_nets"}
    extra = set(rules) - allowed
    if extra:
        raise ValueError(f"Unknown routing rules: {sorted(extra)}")
    if rules.get("backend", "native") not in ("native", "freerouting"):
        raise ValueError("backend must be native or freerouting")
    for key in ("fillet_radius_mm", "detour_mm"):
        number(rules.get(key, 0), key)
    for key in ("max_trials", "max_passes", "timeout_s"):
        if key in rules and (type(rules[key]) is not int or rules[key] < 1):
            raise ValueError(f"{key} must be a positive integer")
    if "optimize_existing" in rules and type(rules["optimize_existing"]) is not bool:
        raise ValueError("optimize_existing must be a boolean")
    if "layers" in rules and (not isinstance(rules["layers"], list) or not rules["layers"]
                              or not all(isinstance(name, str) for name in rules["layers"])):
        raise ValueError("layers must list enabled copper layer names")
    if not isinstance(rules.get("nets", {}), dict):
        raise ValueError("nets must map board net names to rules")
    selected=rules.get("only_nets")
    if selected is not None and (not isinstance(selected,list) or not selected or
            not all(isinstance(n,str) and n for n in selected) or len(set(selected))!=len(selected)):
        raise ValueError("only_nets must be a nonempty list of distinct net names")
    for name, policy in rules.get("nets", {}).items():
        if not isinstance(policy, dict) or set(policy) - {
                "width_mm", "min_length_mm", "max_length_mm", "neckdown_width_mm", "neckdown_length_mm",
                "taper_length_mm","taper_steps","source_pad","waypoints_mm","offset_mm","entry_angle_deg","fillet_radius_mm"}:
            raise ValueError(f"Invalid routing policy for {name}")
        for key, value in policy.items():
            if key in ("source_pad","waypoints_mm","offset_mm","entry_angle_deg","taper_steps"):
                continue
            number(value, f"{name} {key}", 0.000001 if key in ("width_mm","neckdown_width_mm","neckdown_length_mm") else 0)
        if "neckdown_width_mm" in policy or "neckdown_length_mm" in policy:
            if not {"width_mm","neckdown_width_mm","neckdown_length_mm"} <= set(policy):
                raise ValueError(f"{name}: supply width_mm, neckdown_width_mm and neckdown_length_mm together")
            if policy["neckdown_width_mm"] >= policy["width_mm"]:
                raise ValueError(f"{name}: neckdown_width_mm must be less than width_mm")
        if "taper_steps" in policy or "taper_length_mm" in policy:
            steps=policy.get("taper_steps")
            if type(steps) is not int or not 2<=steps<=16 or "taper_length_mm" not in policy or "neckdown_width_mm" not in policy:
                raise ValueError(f"{name}: taper needs neckdown rules, taper_length_mm and 2 to 16 taper_steps")
            increment=(policy["width_mm"]-policy["neckdown_width_mm"])/(steps+1)
            if increment<1e-6 or policy["taper_length_mm"]/steps<max(.01,increment/2):
                raise ValueError(f"{name}: taper intervals must be at least 0.01 mm and accommodate their half-width increase")
        planned=any(k in policy for k in ("waypoints_mm","offset_mm"))
        if "source_pad" in policy or "entry_angle_deg" in policy or "fillet_radius_mm" in policy or planned:
            if not planned or not isinstance(policy.get("source_pad"),str) or "." not in policy["source_pad"]:
                raise ValueError(f"{name}: planned shape needs source_pad and waypoints_mm or offset_mm")
            if ("offset_mm" in policy)==("waypoints_mm" in policy):
                raise ValueError(f"{name}: select one shape definition")
            if "offset_mm" in policy:
                offset=policy["offset_mm"]
                if type(offset) not in (int,float) or not math.isfinite(offset) or abs(offset)<.01:
                    raise ValueError(f"{name}: offset_mm must be signed and at least 0.01 mm in magnitude")
                if not 5<=number(policy.get("entry_angle_deg",45),"entry_angle_deg")<=80:
                    raise ValueError("entry_angle_deg must be between 5 and 80 degrees")
            else:
                points=policy["waypoints_mm"]
                if ("entry_angle_deg" in policy or not isinstance(points,list) or not 1<=len(points)<=12 or
                        not all(isinstance(p,list) and len(p)==2 and all(type(v) in (int,float) and math.isfinite(v) and abs(v)<=2147.48 for v in p) for p in points)):
                    raise ValueError("waypoints_mm needs 1 to 12 finite interior XY coordinate pairs")
        if policy.get("min_length_mm", 0) > policy.get("max_length_mm", math.inf):
            raise ValueError(f"{name}: min_length_mm exceeds max_length_mm")
    if rules.get("backend") == "freerouting":
        unsupported = set(rules) & {"nets", "layers", "fillet_radius_mm", "detour_mm", "optimize_existing","only_nets"}
        if unsupported:
            raise ValueError(f"Freerouting uses project netclasses and layer settings; remove native options {sorted(unsupported)}")
    return rules


def stage_context(source, scratch):
    for ext in (".kicad_pro", ".kicad_dru"):
        companion = source.with_suffix(ext)
        if companion.exists():
            shutil.copy2(companion, scratch / companion.name)
    for name in ("fp-lib-table", "sym-lib-table"):
        table = source.parent / name
        if table.exists():
            (scratch / name).write_text(table.read_text("utf-8").replace(
                "${KIPRJMOD}", source.parent.as_posix()), encoding="utf-8")


def pcb_save(board, path):
    if not pcb.SaveBoard(str(path), board):
        raise RuntimeError(f"Could not write {path}")


def refill(board):
    if any(not zone.GetIsRuleArea() for zone in board.Zones()):
        pcb.ZONE_FILLER(board).Fill(board.Zones())
    board.BuildConnectivity()


def drc(cli, path):
    dest = path.with_suffix(".drc.json")
    result = worker_process.run([str(cli), "pcb", "drc", "--format", "json", "--all-track-errors",
                             "-o", str(dest), str(path)], capture_output=True, text=True, errors="replace")
    if result.returncode:
        raise RuntimeError(f"KiCad DRC failed: {result.stderr or result.stdout}")
    report = json.loads(dest.read_text("utf-8-sig"))
    # Item identity matters: a resolved clearance error cannot mask a new error elsewhere.
    def key(v):
        return (v["type"], v["severity"], v.get("description", ""),
                tuple(sorted((i.get("uuid", ""), str(i.get("pos", ""))) for i in v.get("items", []))))
    return (Counter(key(v) for v in report["violations"] if v["severity"] in {"warning", "error"}),
            len(report["unconnected_items"]))


def length_mm(items):
    return sum(pcb.ToMM(t.GetLength()) for t in items if t.GetClass() in ("PCB_TRACK","PCB_ARC"))


def by_net(board):
    groups = defaultdict(list)
    for pad in board.GetPads():
        if pad.GetNetCode() > 0:
            groups[pad.GetNetname()].append(pad)
    return groups


def tracks_in(board, name):
    return [t for t in board.GetTracks() if t.GetNetname() == name]


def discard_copper(board,items):
    """Let a native container dispose of detached copper without a SWIG-owned track destructor."""
    if not items:
        return
    retired=pcb.BOARD()
    for item in items:
        board.Remove(item)
        retired.Add(item)


def width_rule_holds(board, name, policy, *, include_shape=True):
    """Verify both width and distance from terminal pads on simple native neckdown routes."""
    if include_shape and "source_pad" in policy and not planned_geometry_holds(board,name,policy):
        return False
    if "width_mm" not in policy:
        return True
    tracks = tracks_in(board,name)
    copper = [t for t in tracks if t.GetClass() in ("PCB_TRACK","PCB_ARC")]
    if not copper:
        return False
    if "neckdown_width_mm" not in policy:
        return all(abs(pcb.ToMM(t.GetWidth())-policy["width_mm"]) <= 0.000001 for t in copper)
    pads = by_net(board).get(name,[])
    if len(pads)!=2 or len(copper)!=len(tracks) or len({t.GetLayer() for t in copper})!=1:
        return False
    adjacent = defaultdict(list)
    for i,t in enumerate(copper):
        a = (t.GetStartX(),t.GetStartY())
        b = (t.GetEndX(),t.GetEndY())
        adjacent[a].append((b,i))
        adjacent[b].append((a,i))
    def position(pad):
        point = pad.GetPosition()
        return (point.x,point.y)
    start, finish = map(position,pads)
    if set(k for k,v in adjacent.items() if len(v)==1)!={start,finish} or any(len(v)>2 for v in adjacent.values()):
        return False
    total = length_mm(copper)
    try:
        bins=width_profile(total,policy)
    except ValueError:
        return False
    interior=[end for end,_ in bins[:-1]]
    seen = set()
    at = start
    distance = 0.0
    # Geometry and lengths round to internal nm units at each primitive boundary.
    tolerance_mm = 0.00002
    while at!=finish:
        directions = [(q,i) for q,i in adjacent[at] if i not in seen]
        if len(directions)!=1:
            return False
        at,i = directions[0]
        seen.add(i)
        t = copper[i]
        end = distance+pcb.ToMM(t.GetLength())
        if any(distance+tolerance_mm < cut < end-tolerance_mm for cut in interior):
            return False
        middle = (distance+end)/2
        expected = next(width for limit,width in bins if middle<=limit+tolerance_mm)
        if abs(pcb.ToMM(t.GetWidth())-expected)>0.000001:
            return False
        distance = end
    return len(seen)==len(copper)


def xy(pad):
    point = pad.GetPosition()
    return (pcb.ToMM(point.x), pcb.ToMM(point.y))


def vec(point):
    return pcb.VECTOR2I(round(point[0] * 1e6), round(point[1] * 1e6))


def width_profile(total,policy):
    neck,small,wide=(policy[k] for k in ("neckdown_length_mm","neckdown_width_mm","width_mm"))
    if "taper_steps" not in policy:
        return [(neck,small),(total-neck,wide),(total,small)] if total>2*neck else [(total,small)]
    steps=policy["taper_steps"]
    ramp=policy["taper_length_mm"]
    if total-2*(neck+ramp)<.01:
        raise ValueError("Two terminal tapers need room for at least 0.01 mm of full-width trunk")
    left=[(neck,small)]
    interval=ramp/steps
    for i in range(1,steps+1):
        left.append((interval,small+(wide-small)*i/(steps+1)))
    lengths=[*left,(total-2*(neck+ramp),wide),*reversed(left)]
    ends=itertools.accumulate(length for length,_ in lengths)
    return [(end,w) for end,(_,w) in zip(ends,lengths)]


def planned_path(pads,policy,width):
    if len(pads)!=2:
        raise ValueError("A designed path requires exactly two pads")
    def anchor(p):
        return p.GetParentFootprint().GetReference()+"."+p.GetNumber()
    first=[p for p in pads if anchor(p)==policy["source_pad"]]
    if len(first)!=1:
        raise ValueError(f"Source pad {policy['source_pad']} must be a unique terminal of its net")
    a=xy(first[0])
    b=xy(next(p for p in pads if anchor(p)!=policy["source_pad"]))
    if "waypoints_mm" in policy:
        points=[a,*map(tuple,policy["waypoints_mm"]),b]
    else:
        span=math.dist(a,b)
        if span<=.01:
            raise ValueError("Coincident or too-close trace terminals")
        dx,dy=(b[0]-a[0])/span,(b[1]-a[1])/span
        h=policy["offset_mm"]
        run=abs(h)/math.tan(math.radians(policy.get("entry_angle_deg",45)))
        if 2*run>=span-.01:
            raise ValueError("The offset/angle combination leaves no straight trunk")
        points=[a,(a[0]+run*dx-h*dy,a[1]+run*dy+h*dx),
                (b[0]-run*dx-h*dy,b[1]-run*dy+h*dx),b]
    radius=policy.get("fillet_radius_mm",0)
    if any(abs(v)>2147.48 for point in points for v in point):
        raise ValueError("Requested path exceeds KiCad's internal coordinate range")
    if radius and radius<=width/2:
        raise ValueError("Fillet radius must exceed half the trunk width")
    sections=list(zip(points,points[1:]))
    if any(math.dist(p,q)<.01 for p,q in sections):
        raise ValueError("Adjacent path points must be at least 0.01 mm apart")
    def orient(a,b,c):
        return (b[0]-a[0])*(c[1]-a[1])-(b[1]-a[1])*(c[0]-a[0])
    def point_distance(p,a,b):
        u=((p[0]-a[0])*(b[0]-a[0])+(p[1]-a[1])*(b[1]-a[1]))/math.dist(a,b)**2
        u=max(0,min(1,u))
        return math.dist(p,(a[0]+u*(b[0]-a[0]),a[1]+u*(b[1]-a[1])))
    for i,(a,b) in enumerate(sections):
        for c,d in sections[i+2:]:
            crossing=orient(a,b,c)*orient(a,b,d)<0 and orient(c,d,a)*orient(c,d,b)<0
            if crossing or min(point_distance(a,c,d),point_distance(b,c,d),point_distance(c,a,b),point_distance(d,a,b))<=width:
                raise ValueError("Requested path crosses or overlaps its own nonadjacent copper")
    for (a,b),(_,c) in zip(sections,sections[1:]):
        u,v=math.dist(a,b),math.dist(b,c)
        cosine=sum((b[k]-a[k])*(c[k]-b[k]) for k in (0,1))/(u*v)
        angle=math.acos(max(-1,min(1,cosine)))
        if not .5<=math.degrees(angle)<=150 or radius*math.tan(angle/2)>.45*min(u,v):
            raise ValueError("Collinear, hairpin or too-short corner for the requested tangent radius")
    return points


def planned_geometry_holds(board,name,policy):
    existing=tracks_in(board,name)
    if not existing or any(t.GetClass() not in ("PCB_TRACK","PCB_ARC") for t in existing) or len({t.GetLayer() for t in existing})!=1:
        return False
    width=policy.get("width_mm",pcb.ToMM(existing[0].GetWidth()))
    try:
        points=planned_path(by_net(board).get(name,[]),policy,width)
        expected=build_tracks(board,points,existing[0].GetLayer(),existing[0].GetNetCode(),width,policy.get("fillet_radius_mm",0))
        expected=add_neckdowns(board,expected,policy)
    except ValueError:
        return False
    def fingerprint(track):
        a=(track.GetStartX(),track.GetStartY())
        b=(track.GetEndX(),track.GetEndY())
        points=sorted((a,b))
        if isinstance(track,pcb.PCB_ARC):
            points.append((track.GetMid().x,track.GetMid().y))
        return track.GetClass(),track.GetWidth(),points
    rows=sorted(map(fingerprint,existing))
    reference=sorted(map(fingerprint,expected))
    return len(rows)==len(reference) and all(p[:2]==q[:2] and all(math.dist(a,b)<=3 for a,b in zip(p[2],q[2])) for p,q in zip(rows,reference))


def path_options(a, b, detour, target, fillet):
    dx, dy = b[0] - a[0], b[1] - a[1]
    dist = math.hypot(dx, dy)
    if dist < 0.000001:
        return
    unit = (dx / dist, dy / dist)
    def offset(s, t):
        return (a[0]+s*unit[0]-t*unit[1], a[1]+s*unit[1]+t*unit[0])
    # Symmetric 45-degree trombone, translated to the segment's own coordinate system.
    if target > dist:
        def meander(height, sign):
            if height < dist/2:
                return [a, offset(height, sign*height), offset(dist-height, sign*height), b]
            return [a, offset(dist/2, sign*height), b]
        # A circular fillet shortens a polygonal elbow. Tune against the actual
        # nm-quantized KiCad arc length so a tight length window also works with curves.
        low, high = 0.0, target+2*fillet
        for _ in range(32):
            mid = (low+high)/2
            measured = 0
            for segment in copper_geometry(meander(mid, 1), fillet):
                if len(segment)==2:
                    measured += math.dist(*segment)
                else:
                    arc = pcb.PCB_ARC(None)
                    arc.SetStart(vec(segment[0]))
                    arc.SetMid(vec(segment[1]))
                    arc.SetEnd(vec(segment[2]))
                    measured += pcb.ToMM(arc.GetLength())
            if measured < target:
                low = mid
            else:
                high = mid
        for sign in (1,-1):
            yield meander(high,sign)
    diagonal = min(abs(dx), abs(dy))
    sx, sy = math.copysign(diagonal, dx), math.copysign(diagonal, dy)
    yield [a, (a[0]+sx, a[1]+sy), b]
    yield [a, (b[0]-sx, b[1]-sy), b]
    yield [a, b]
    for scale in (1, -1, 2, -2):
        height = min(detour, dist/4)*scale
        yield [a, offset(abs(height), height), offset(dist-abs(height), height), b]


def copper_geometry(points, radius):
    """Create line and circular arc primitives, rounding only interior corners."""
    points = [p for i, p in enumerate(points) if i == 0 or math.dist(points[i-1], p) > 1e-6]
    start = points[0]
    for a, corner, b in zip(points, points[1:], points[2:]):
        left, right = math.dist(a, corner), math.dist(corner, b)
        u = tuple((corner[i]-a[i])/left for i in (0, 1))
        v = tuple((b[i]-corner[i])/right for i in (0, 1))
        angle = math.acos(max(-1, min(1, sum(x*y for x, y in zip(u,v)))))
        trim = min(radius*math.tan(angle/2), left*0.45, right*0.45)
        if trim < 1e-5 or angle >= math.pi-1e-6:
            yield (start, corner)
            start = corner
            continue
        p = tuple(corner[i]-u[i]*trim for i in (0, 1))
        q = tuple(corner[i]+v[i]*trim for i in (0, 1))
        mid = tuple(corner[i]+(p[i]+q[i]-2*corner[i])/(2+2*math.cos(angle/2)) for i in (0, 1))
        yield (start, p)
        yield (p, mid, q)
        start = q
    if math.dist(start, points[-1]) > 1e-6:
        yield (start, points[-1])


def build_tracks(board, path, layer, net, width, fillet):
    items = []
    for segment in copper_geometry(path, fillet):
        item = pcb.PCB_ARC(board) if len(segment) == 3 else pcb.PCB_TRACK(board)
        item.SetStart(vec(segment[0]))
        if len(segment) == 3:
            item.SetMid(vec(segment[1]))
        item.SetEnd(vec(segment[-1]))
        item.SetWidth(pcb.FromMM(width))
        item.SetNetCode(net)
        item.SetLayer(layer)
        items.append(item)
    return items


def along(track, fraction):
    """Return an internal-unit point at a normalized centreline distance."""
    a,b = track.GetStart(),track.GetEnd()
    if fraction==0:
        return a
    if fraction==1:
        return b
    if not isinstance(track,pcb.PCB_ARC):
        return pcb.VECTOR2I(round(a.x+(b.x-a.x)*fraction),round(a.y+(b.y-a.y)*fraction))
    center,mid = track.GetCenter(),track.GetMid()
    def angle(p):
        return math.atan2(p.y-center.y,p.x-center.x)
    begin = angle(a)
    sweep = (angle(b)-begin) % math.tau
    if (angle(mid)-begin) % math.tau > sweep:
        sweep -= math.tau
    radius = math.hypot(a.y-center.y,a.x-center.x)
    end = begin+sweep*fraction
    return pcb.VECTOR2I(round(center.x+radius*math.cos(end)),round(center.y+radius*math.sin(end)))


def add_neckdowns(board, copper, policy):
    if "neckdown_width_mm" not in policy:
        return copper
    if any(t.GetClass() not in ("PCB_TRACK","PCB_ARC") for t in copper):
        raise ValueError("Terminal width profiles require line or arc centerlines")
    bins=width_profile(length_mm(copper),policy)
    transitions=[end for end,_ in bins[:-1]]
    distance = 0.0
    new = []
    for track in copper:
        length = pcb.ToMM(track.GetLength())
        end = distance+length
        cuts = [distance,*[c for c in transitions if distance+0.000001<c<end-0.000001],end]
        for first,last in zip(cuts,cuts[1:]):
            at = (first+last)/2
            width=next(w for limit,w in bins if at<=limit+1e-6)
            if len(cuts)==2:
                part = track
            else:
                f=0.0 if first==distance else (first-distance)/length
                g=1.0 if last==end else (last-distance)/length
                part=pcb.PCB_ARC(board) if isinstance(track,pcb.PCB_ARC) else pcb.PCB_TRACK(board)
                part.SetStart(along(track,f))
                if isinstance(part,pcb.PCB_ARC):
                    part.SetMid(along(track,(f+g)/2))
                part.SetEnd(along(track,g))
                part.SetLayer(track.GetLayer())
                part.SetNetCode(track.GetNetCode())
            part.SetWidth(pcb.FromMM(width))
            new.append(part)
        distance = end
    return new


def length_ok(value, policy):
    return (policy.get("min_length_mm", 0)-1e-5 <= value
            <= policy.get("max_length_mm", math.inf)+1e-5)


class RoutingRun:
    def __init__(self, board, work, cli, rules, frames):
        self.board, self.work, self.cli, self.rules, self.frames = board, work, cli, rules, frames
        self.trials = self.accepted = self.snapshots = 0
        self.events = []
        self.pads = by_net(board)
        if set(rules.get("only_nets",[]))-set(self.pads):
            raise ValueError("only_nets contains a net without pads")
        for name, policy in rules.get("nets", {}).items():
            if name not in self.pads:
                raise ValueError(f"No pads on requested net {name}")
            if ("min_length_mm" in policy or "max_length_mm" in policy) and len(self.pads[name]) != 2:
                raise ValueError(f"Length targets require a two-pad net: {name}")
            if "neckdown_width_mm" in policy and len(self.pads[name])!=2:
                raise ValueError(f"Pad escape neckdowns require an unbranched two-pad net: {name}")
            if "source_pad" in policy:
                planned_path(self.pads[name],policy,policy.get("width_mm",0))
        self.layers = [board.GetLayerID(n) for n in rules.get("layers", ["F.Cu", "B.Cu"])]
        if any(l < 0 or not pcb.IsCopperLayer(l) or not board.IsLayerEnabled(l) for l in self.layers):
            raise ValueError("Requested layer is not enabled copper")
        refill(board)
        pcb_save(board, work)
        self.violations, self.opens = drc(cli, work)
        self._read_open_nets(work)
        self.initial_opens = self.opens
        self.frame()

    def frame(self):
        if self.frames:
            self.snapshots += 1
            atomic_copy(self.work, self.frames / f"{self.snapshots:06d}.kicad_pcb")

    def _read_open_nets(self,path):
        records=json.loads(path.with_suffix(".drc.json").read_text("utf-8-sig"))["unconnected_items"]
        names={item.m_Uuid.AsString():item.GetNetname() for item in
               [*self.board.GetPads(),*self.board.GetTracks(),*self.board.Zones()]}
        self.open_nets=set()
        for record in records:
            involved={names.get(item.get("uuid")) for item in record.get("items",[])}
            # Unknown DRC item identities must not filter out a potentially open net.
            if not involved or None in involved or "" in involved:
                self.open_nets=set(self.pads)
                return
            self.open_nets.update(involved)

    def test(self, new, removed=(), equal_opens=False, width_check=None):
        self.trials += 1
        # Each speculative edit gets a fresh native board. In particular, a bad
        # route can never leave stale native connectivity or ownership on the next
        # board that KiCad is asked to save.
        with tempfile.TemporaryDirectory(prefix="trial-",dir=self.work.parent) as directory:
            path=Path(directory)/self.work.name
            stage_context(self.work,path.parent)
            shutil.copy2(self.work,path)
            trial=pcb.LoadBoard(str(path))
            removed_ids={t.m_Uuid.AsString() for t in removed}
            withdrawn=[t for t in trial.GetTracks() if t.m_Uuid.AsString() in removed_ids]
            if len(withdrawn)!=len(removed_ids):
                raise ValueError("Requested replacement did not match the accepted board copper")
            discard_copper(trial,withdrawn)
            for proposal in new:
                item=proposal.Duplicate().Cast()
                item.SetParent(trial)
                item.SetNetCode(trial.GetNetcodeFromNetname(proposal.GetNetname()))
                trial.Add(item)
            refill(trial)
            pcb_save(trial,path)
            errors,opens=drc(self.cli,path)
            if errors-self.violations or not (opens<self.opens or equal_opens and opens==self.opens):
                return False
            if width_check and not width_rule_holds(pcb.LoadBoard(str(path)),*width_check):
                return False
            atomic_copy(path,self.work)
            shutil.copy2(path.with_suffix(".drc.json"),self.work.with_suffix(".drc.json"))
        self.board=pcb.LoadBoard(str(self.work))
        self.board.BuildConnectivity()
        self.pads=by_net(self.board)
        self._read_open_nets(self.work)
        self.violations,self.opens=errors,opens
        self.accepted+=1
        self.frame()
        return True

    def native(self):
        for name in sorted(self.pads):
            if "only_nets" in self.rules and name not in self.rules["only_nets"]:
                continue
            if name not in self.open_nets and not self.rules.get("optimize_existing",False):
                continue
            policy = self.rules.get("nets", {}).get(name, {})
            pads=self.pads[name]
            pairs = sorted(itertools.combinations(pads, 2), key=lambda ab: math.dist(xy(ab[0]),xy(ab[1])))
            identities=[(a.m_Uuid.AsString(),b.m_Uuid.AsString()) for a,b in pairs]
            for first,second in identities:
                if self.trials >= self.rules.get("max_trials", 64):
                    return
                # The accepted native board changes after a successful edit.
                # Resolve terminal references against that exact board each time.
                live_board=self.board
                pads=self.pads[name]
                index={p.m_Uuid.AsString():p for p in pads}
                a,b=index[first],index[second]
                prior = tracks_in(self.board, name)
                simple=bool(prior) and simple_two_terminal(prior,pads)
                connected = name not in self.open_nets or simple or pads_connected(live_board,a,b)
                optimize = (connected and self.rules.get("optimize_existing", False) and len(pads)==2
                            and prior and not any(t.IsLocked() or t.GetClass()=="PCB_VIA" for t in prior))
                if prior and ("source_pad" in policy or "taper_steps" in policy):
                    if not simple:
                        continue
                if connected and not optimize:
                    continue
                removed = prior if optimize else []
                netclasses=live_board.GetAllNetClasses()
                c = netclasses.get(a.GetNetClassName(), netclasses.get("Default"))
                width = policy.get("width_mm", pcb.ToMM(c.GetTrackWidth() if c else self.board.GetDesignSettings().GetCurrentTrackWidth()))
                if width <= 0:
                    raise ValueError(f"Supply a positive width_mm for {name}")
                target = policy.get("min_length_mm", 0)
                for layer in self.layers:
                    if not a.IsOnLayer(layer) or not b.IsOnLayer(layer):
                        continue
                    seen = set()
                    fillet = (policy.get("fillet_radius_mm",0) if "source_pad" in policy else self.rules.get("fillet_radius_mm",0))
                    paths = ([planned_path(pads,policy,width)] if "source_pad" in policy else
                             path_options(xy(a), xy(b), self.rules.get("detour_mm", 1.0), target, fillet))
                    for path in paths:
                        new = build_tracks(self.board, path, layer, a.GetNetCode(), width, fillet)
                        if "taper_length_mm" in policy and length_mm(new)<2*(policy["neckdown_length_mm"]+policy["taper_length_mm"])+.01:
                            continue
                        new = add_neckdowns(self.board,new,policy)
                        signature = tuple((t.GetStartX(), t.GetStartY(), t.GetEndX(), t.GetEndY()) for t in new)
                        if not signature or signature in seen:
                            continue
                        seen.add(signature)
                        total = length_mm(new)
                        old_length = length_mm(prior)
                        if not length_ok(total + (0 if optimize else old_length), policy):
                            continue
                        widths_match = not optimize or width_rule_holds(self.board,name,policy)
                        if optimize and widths_match and length_ok(old_length, policy) and total >= old_length-1e-5:
                            continue
                        width_check = (name,policy) if "neckdown_width_mm" in policy or "source_pad" in policy else None
                        if self.test(new, removed, bool(optimize), width_check):
                            self.events.append({"net":name, "layer":self.board.GetLayerName(layer),
                                                "action":("reshape" if "source_pad" in policy or "taper_steps" in policy else "shorten") if optimize else "connect", "width_mm":width,
                                                "widths_mm":sorted({pcb.ToMM(t.GetWidth()) for t in new}),
                                                "new_copper_mm":round(total,6), "arcs":sum(isinstance(t,pcb.PCB_ARC) for t in new)})
                            break
                        if self.trials >= self.rules.get("max_trials", 64):
                            return
                    else:
                        continue
                    break

    def external(self):
        if not self.opens:
            return
        cache = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "KiCadCircuitSuite" / "tools"
        jar = Path(self.rules.get("freerouting_jar") or os.environ.get("FREEROUTING_JAR") or cache/"freerouting-2.6.0.jar").resolve()
        java = self.rules.get("java") or os.environ.get("FREEROUTING_JAVA") or str(cache/"jre25/bin/java.exe")
        if not Path(java).is_file():
            java = shutil.which(java) or (shutil.which("java") if "java" not in self.rules else None)
        if not jar.is_file() or not java:
            raise ValueError("Freerouting needs freerouting_jar and java (JRE 25 for Freerouting 2.6.0)")
        dsn, ses = self.work.with_suffix(".dsn"), self.work.with_suffix(".ses")
        scratch = pcb.LoadBoard(str(self.work))
        for item in scratch.GetTracks():
            item.SetLocked(True)
        if not pcb.ExportSpecctraDSN(scratch, str(dsn)):
            raise RuntimeError("KiCad DSN export failed")
        command = [java, "-jar", str(jar), "-de", str(dsn), "-do", str(ses),
                   "--gui.enabled=false", "--api_server.enabled=false",
                   "--usage_and_diagnostic_data.disable_analytics=true",
                   f"--router.autorouter.max_passes={self.rules.get('max_passes', 25)}",
                   f"--user_data_path={self.work.parent/'freerouting'}"]
        result = worker_process.run(command, cwd=self.work.parent, timeout=self.rules.get("timeout_s", 300),
                                capture_output=True, text=True, errors="replace")
        if result.returncode or not ses.exists():
            raise RuntimeError(f"Freerouting produced no usable session ({result.returncode}): {(result.stdout+result.stderr)[-1500:]}")
        if not pcb.ImportSpecctraSES(scratch, str(ses)):
            raise RuntimeError("KiCad SES import failed")
        # Import only new geometry onto the original board; preserve all original UUIDs and locks.
        original = Counter(geometry_key(t) for t in self.board.GetTracks())
        additions = []
        for t in scratch.GetTracks():
            key = geometry_key(t)
            if original[key]:
                original[key] -= 1
            else:
                item=t.Duplicate().Cast()
                item.SetNetCode(self.board.GetNetcodeFromNetname(t.GetNetname()))
                additions.append(item)
        if additions:
            accepted = self.test(additions)
            self.events.append({"action":"freerouting", "items":len(additions),"accepted":accepted})


def geometry_key(t):
    if t.GetClass()=="PCB_VIA":
        via=t if isinstance(t,pcb.PCB_VIA) else pcb.Cast_to_PCB_VIA(t)
        board=via.GetBoard()
        widths=tuple((layer,via.GetWidth(layer)) for layer in via.GetLayerSet().Seq()
                     if pcb.IsCopperLayer(layer) and (board is None or board.IsLayerEnabled(layer)))
        return (via.GetClass(),via.GetNetname(),via.TopLayer(),widths,tuple(via.GetPosition()),
                (via.GetDrillValue(),via.BottomLayer(),via.GetViaType()))
    ends = tuple(sorted(((t.GetStartX(), t.GetStartY()), (t.GetEndX(), t.GetEndY()))))
    extra = ()
    if t.GetClass()=="PCB_ARC":
        arc=t if isinstance(t,pcb.PCB_ARC) else pcb.Cast_to_PCB_ARC(t)
        extra = (arc.GetMid().x,arc.GetMid().y)
    return (t.GetClass(), t.GetNetname(), t.GetLayer(), t.GetWidth(), ends, extra)


def simple_two_terminal(tracks,pads):
    if len(pads)!=2 or any(t.GetClass() not in ("PCB_TRACK","PCB_ARC") for t in tracks) or len({t.GetLayer() for t in tracks})!=1:
        return False
    if any(not pad.IsOnLayer(tracks[0].GetLayer()) for pad in pads):
        return False
    graph=defaultdict(list)
    for t in tracks:
        a,b=tuple(t.GetStart()),tuple(t.GetEnd())
        graph[a].append(b)
        graph[b].append(a)
    start,end=[tuple(p.GetPosition()) for p in pads]
    if set(k for k,v in graph.items() if len(v)==1)!={start,end} or any(len(v)>2 for v in graph.values()):
        return False
    seen=set()
    queue=[start]
    while queue:
        node=queue.pop()
        if node not in seen:
            seen.add(node)
            queue.extend(graph[node])
    return len(seen)==len(graph)


def pads_connected(board,a,b):
    """Walk actual pad/track/via contacts; GetConnectedPads alone is one hop."""
    target=b.m_Uuid.AsString()
    connectivity=board.GetConnectivity()
    visited=set()
    frontier=[a]
    while frontier:
        item=frontier.pop()
        uid=item.m_Uuid.AsString()
        if uid==target:
            return True
        if uid in visited:
            continue
        visited.add(uid)
        frontier.extend(connectivity.GetConnectedPads(item))
        frontier.extend(connectivity.GetConnectedTracks(item))
    return False


def atomic_copy(source,dest):
    """Publish the exact file that passed DRC, also used for intermediate frames."""
    dest.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as folder:
        path=Path(folder)/dest.name
        shutil.copy2(source,path)
        os.replace(path,dest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--rules", type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--frames", type=Path)
    parser.add_argument("--kicad-cli", type=Path)
    args = parser.parse_args()
    source, output = args.input.resolve(), args.output.resolve()
    if source == output or source.suffix != ".kicad_pcb" or output.suffix != ".kicad_pcb":
        raise ValueError("Input and output must be distinct .kicad_pcb files")
    if not source.is_file():
        raise FileNotFoundError(source)
    if args.report and (args.report.resolve() in (source,output) or args.report.suffix.lower() != ".json"):
        raise ValueError("Report must be a separate .json file")
    if args.frames:
        args.frames.mkdir(parents=True, exist_ok=True)
        if any(args.frames.glob("*.kicad_pcb")):
            raise ValueError("Frames directory already contains board snapshots")
    rules = check_rules(json.loads(args.rules.read_text("utf-8-sig")) if args.rules else {})
    cli = args.kicad_cli or Path(sys.executable).with_name("kicad-cli.exe" if os.name=="nt" else "kicad-cli")
    if not cli.is_file():
        cli = shutil.which("kicad-cli")
    if not cli:
        raise RuntimeError("kicad-cli is required for candidate validation")
    with tempfile.TemporaryDirectory(prefix="kicad-route-") as tmp:
        work = Path(tmp)/source.name
        stage_context(source, work.parent)
        shutil.copy2(source, work)
        board = pcb.LoadBoard(str(work))
        run = RoutingRun(board, work, cli, rules, args.frames)
        backend = rules.get("backend", "native")
        if backend == "native":
            run.native()
        else:
            run.external()
        saved=pcb.LoadBoard(str(work))
        run.violations,run.opens=drc(cli,work)
        lengths = {name:round(length_mm(tracks_in(saved, name)),6) for name in sorted(run.pads)}
        missed = [name for name, policy in rules.get("nets", {}).items() if not length_ok(lengths[name], policy)]
        missed_width = [name for name,policy in rules.get("nets",{}).items() if not width_rule_holds(saved,name,policy,include_shape=False)]
        missed_shape=[name for name,policy in rules.get("nets",{}).items() if "source_pad" in policy and not planned_geometry_holds(saved,name,policy)]
        report = {"backend":backend, "initial_opens":run.initial_opens,"remaining_opens":run.opens,
                  "status":"routed" if run.opens==0 and not run.violations and not missed and not missed_width and not missed_shape else "partial",
                  "drc_findings":sum(run.violations.values()),"trials":run.trials,
                  "accepted":run.accepted,"length_mm":lengths,"unmet_length_rules":missed,"unmet_width_rules":missed_width,
                  "unmet_geometry_rules":missed_shape,"events":run.events}
        atomic_copy(work,output)
    encoded = json.dumps(report, indent=2)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(encoded+"\n", encoding="utf-8")
    print(encoded)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
