"""Structural ground bonds on the saved copper of an assembled KiCad board."""
from collections import defaultdict, deque
import re


class _Components:
    def __init__(self):
        self.parents={}

    def root(self,key):
        p=self.parents.setdefault(key,key)
        while self.parents[p]!=p:
            self.parents[p]=self.parents[self.parents[p]]
            p=self.parents[p]
        self.parents[key]=p
        return p

    def join(self,a,b):
        a,b=self.root(a),self.root(b)
        if a!=b:
            self.parents[b]=a


def _contacts(shapes,groups):
    """Connect shapes by actual KiCad copper collision on the same net and layer."""
    for entries in groups.values():
        active=[]
        for ix in sorted(entries,key=lambda i:shapes[i][1].GetX()):
            geom,box,_,_=shapes[ix]
            active=[j for j in active if shapes[j][1].GetRight()>=box.GetX()]
            for j in active:
                other,bb,_,_=shapes[j]
                if bb.GetY()<=box.GetBottom() and box.GetY()<=bb.GetBottom() and geom.Collide(other):
                    yield ix,j
            active.append(ix)


def _physical(board, nets, tie=None):
    import pcbnew as k

    shapes=[]
    by_layer=defaultdict(list)
    pad_shapes=defaultdict(list)
    components=_Components()
    layers=list(board.GetEnabledLayers().CuStack())

    def add(shape,layer,net,owner,part=0):
        i=len(shapes)
        shapes.append((shape,shape.BBox(),owner,f"{owner}/{layer}/{part}"))
        by_layer[("" if tie else net,layer)].append(i)
        components.root(i)
        return i

    def copper(item,net,owner,plated=False):
        selected=[l for l in layers if item.IsOnLayer(l) and
                  (not hasattr(item,"FlashLayer") or item.FlashLayer(l))]
        nodes=[add(item.GetEffectiveShape(l),l,net,owner) for l in selected]
        if plated:
            for node in nodes[1:]:
                components.join(nodes[0],node)
        return nodes

    footprints=[tie] if tie else board.GetFootprints()
    for fp in footprints:
        for pad in fp.Pads():
            net=pad.GetNetname()
            if (not tie and net not in nets) or pad.GetAttribute()==k.PAD_ATTRIB_NPTH:
                continue
            uid=pad.m_Uuid.AsString()
            pad_shapes[uid]=copper(pad,net,uid,pad.GetAttribute()==k.PAD_ATTRIB_PTH)
    if tie:
        for item in tie.GraphicalItems():
            if item.GetLayer() in layers and isinstance(item,k.PCB_SHAPE):
                copper(item,"",item.m_Uuid.AsString())
    else:
        for item in board.GetTracks():
            if item.GetNetname() in nets:
                is_via=item.GetClass()=="PCB_VIA"
                if is_via and not isinstance(item,k.PCB_VIA):
                    item=k.Cast_to_PCB_VIA(item)
                copper(item,item.GetNetname(),item.m_Uuid.AsString(),is_via)
    for zone in (tie.Zones() if tie else board.Zones()):
        if zone.GetIsRuleArea() or (not tie and zone.GetNetname() not in nets):
            continue
        for layer in layers:
            if not zone.HasFilledPolysForLayer(layer):
                continue
            filled=zone.GetFilledPolysList(layer)
            for island in range(filled.OutlineCount()):
                shape=k.SHAPE_POLY_SET()
                shape.AddOutline(filled.COutline(island))
                for hole in range(filled.HoleCount(island)):
                    shape.AddHole(filled.CHole(island,hole))
                add(shape,layer,zone.GetNetname(),zone.m_Uuid.AsString(),island)
    for a,b in _contacts(shapes,by_layer):
        components.join(a,b)
    owners=defaultdict(set)
    labels=defaultdict(list)
    for i,(_,_,owner,label) in enumerate(shapes):
        owners[components.root(i)].add(owner)
        labels[components.root(i)].append(label)
    # Label islands by a persistent copper/pad UUID, independent of enumeration order.
    first={group:min(names) for group,names in labels.items()}
    return {uid:{first[components.root(i)] for i in indexes
                 if len(owners[components.root(i)])>1} for uid,indexes in pad_shapes.items()}


def _zero_resistor(fp):
    standard_package=re.match(r"Resistor_(?:SMD|THT):R_",fp.GetFPIDAsString(),re.I)
    if not standard_package and not re.fullmatch(r"R[0-9]+[A-Za-z]?",fp.GetReference(),re.I):
        return False
    value=fp.GetValue().strip().upper().replace("Ω","OHM")
    return bool(re.fullmatch(r"(?:0+(?:\.0+)?\s*(?:R|OHMS?)?|0*R0+)",value))


def pad_islands(board,nets):
    """Map pad UUIDs to saved connected-copper island IDs on selected nets."""
    return _physical(board,set(nets))


def _tie_groups(board,fp):
    """Use KiCad's parsed memberships and check each against footprint-local copper."""
    pads=list(fp.Pads())
    memberships={tuple(sorted({peer.GetNumber() for peer in fp.GetNetTiePads(p)})) for p in pads}
    local=_physical(board,(),fp)
    for numbers in sorted(numbers for numbers in memberships if len(numbers)>=2):
        group=[p for p in pads if p.GetNumber() in numbers]
        contacts=[local.get(p.m_Uuid.AsString(),set()) for p in group]
        continuous=(contacts and all(len(c)==1 and c==contacts[0] for c in contacts)
                    and not any(local.get(p.m_Uuid.AsString(),set())&contacts[0] for p in pads if p.GetNumber() not in numbers))
        yield numbers,bool(continuous)


def continuous_tie_group(board,footprint,pad_a,pad_b):
    """Whether two pad numbers or KiCad PADs share an isolated, etched net-tie group."""
    if not footprint.IsNetTie():
        return False
    numbers=[]
    for pad in (pad_a,pad_b):
        if isinstance(pad,str):
            number=pad
        else:
            if pad.GetParentFootprint().m_Uuid.AsString()!=footprint.m_Uuid.AsString():
                return False
            number=pad.GetNumber()
        numbers.append(number)
    return numbers[0]!=numbers[1] and any(valid and set(numbers)<=set(group)
                                         for group,valid in _tie_groups(board,footprint))


def _cycles(bonds):
    # A net tie is one junction, even if three or more distinct nets meet there.
    forest=defaultdict(list)
    sets=_Components()
    cycles=[]
    def path(a,b):
        previous={a:None}
        queue=deque([a])
        while queue and b not in previous:
            node=queue.popleft()
            for other in forest[node]:
                if other not in previous:
                    previous[other]=node
                    queue.append(other)
        result=[]
        while b is not None:
            result.append(b)
            b=previous[b]
        return result[::-1]
    for bond in bonds:
        link=("bond",bond["id"])
        for pin in sorted({(v["net"],v["island"]) for v in bond["terminals"]}):
            node=("island",*pin)
            if sets.root(link)==sets.root(node):
                ring=path(link,node)
                cycles.append(dict(bonds=[n[1] for n in ring if n[0]=="bond"],
                                   nets=[n[1] for n in ring if n[0]=="island"],
                                   islands=[n[2] for n in ring if n[0]=="island"]))
            else:
                sets.join(link,node)
                forest[link].append(node)
                forest[node].append(link)
    return cycles


def scan_board_bonds(board_path,reference_nets):
    """Inventory physical zero-ohm links and net-tie groups; return independent bond cycles."""
    import pcbnew as k

    if not isinstance(reference_nets,(list,tuple,set)) or any(not isinstance(n,str) or not n for n in reference_nets):
        raise ValueError("reference_nets must be a list of named KiCad nets")
    nets=set(reference_nets)
    if len(nets)<2:
        raise ValueError("Select at least two distinct reference nets")
    board=k.LoadBoard(str(board_path))
    unknown={name for name in nets if not board.FindNet(name)}
    if unknown:
        raise ValueError(f"Reference nets missing from board: {sorted(unknown)}")
    candidates=[]
    ignored=[]
    for fp in sorted(board.GetFootprints(),key=lambda f:f.GetReference()):
        ref=fp.GetReference()
        pads=list(fp.Pads())
        if len({p.GetNetname() for p in pads}&nets)<2:
            continue
        if fp.IsNetTie():
            groups=[(f"{ref}:group-{i}",numbers,valid) for i,(numbers,valid) in enumerate(_tie_groups(board,fp),1)]
            kind="net_tie"
        elif _zero_resistor(fp) and len(pads)==2 and len({p.GetNumber() for p in pads})==2:
            groups=[(ref,[p.GetNumber() for p in pads],True)]
            kind="zero_ohm"
        else:
            continue
        if fp.IsDNP() and kind=="zero_ohm":
            ignored.append(dict(ref=ref,reason="DNP"))
            continue
        for key,numbers,valid in groups:
            group=[p for p in pads if p.GetNumber() in numbers]
            retained=[p for p in group if p.GetNetname() in nets]
            if len({p.GetNetname() for p in retained})<2:
                continue
            if not valid:
                ignored.append(dict(ref=ref,id=key,reason="Declared group lacks an isolated continuous footprint copper connection"))
                continue
            candidates.append((ref,key,kind,retained,bool(fp.IsDNP())))
    physical=_physical(board,nets) if candidates else {}
    bonds=[]
    for ref,key,kind,pads,dnp in candidates:
        terminals=[]
        for p in sorted(pads,key=lambda pad:(pad.GetNumber(),pad.GetNetname())):
            islands=physical.get(p.m_Uuid.AsString(),set())
            if len(islands)!=1:
                ignored.append(dict(ref=ref,id=key,reason=f"{ref}.{p.GetNumber()} has no unique connected same-net copper island"))
                break
            terminals.append(dict(net=p.GetNetname(),pad=f"{ref}.{p.GetNumber()}",island=next(iter(islands))))
        else:
            bonds.append(dict(ref=ref,id=key,kind=kind,footprint_dnp=dnp,pads=[t["pad"] for t in terminals],
                              nets=sorted({t["net"] for t in terminals}),terminals=terminals))
    cycles=_cycles(bonds)
    return dict(reference_nets=sorted(nets),bonds=bonds,cycles=cycles,cycle_rank=len(cycles),ignored=ignored,
                scope="Structural candidates among the selected board nets, recognized fitted two-pad zero-ohm resistors, and etched net-tie groups. Uses saved zone fills and same-layer physical contacts. Board DRC, assembly substitutions, cable or chassis paths, other link components, excitation and operating loop current require separate checks.")
