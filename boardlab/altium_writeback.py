"""Bounded Altium copper edits with independent KiCad reimport and DRC."""
from collections import Counter,defaultdict
import json
import math
import os
from pathlib import Path
import re
import shutil
import struct
import sys
import tempfile

from altium_cfb import rewrite_streams
from altium_ole import open_ole
from altium_pcb import _sha,import_pcb,kicad_python,native_records,properties,publish_new
import worker_process


SECTIONS={"PCB_TRACK":("Tracks6",4,29),"PCB_ARC":("Arcs6",1,41)}
TOKENS=re.compile(r'"(?:\\.|[^"\\])*"|[()]|[^\s()"]+')
NM_TOLERANCE=60


def _root_sections(path):
    """Fingerprint complete non-routing sections while separating generated zone fill."""
    stack=[]
    fixed=defaultdict(list)
    fill=[]
    for m in TOKENS.finditer(path.read_text(encoding="utf-8-sig")):
        token=m.group()
        if token=="(":
            stack.append([])
        elif token==")":
            node=tuple(stack.pop())
            if len(stack)==1:
                kind=node[0]
                if kind=="zone":
                    owner=tuple(v for v in node[1:] if isinstance(v,tuple) and v[0] in ("net_name","name","layer","layers","polygon"))
                    fill.extend((owner,v) for v in node[1:] if isinstance(v,tuple) and v[0] in ("filled_polygon","fill_segments"))
                    node=tuple(v for v in node if not(isinstance(v,tuple) and v[0] in ("filled_polygon","fill_segments")))
                if kind in ("segment","arc"):
                    known={"start","end","mid","width","layer","net","uuid","locked"}
                    supplementary=tuple(v for v in node[1:] if not(isinstance(v,tuple) and v[0] in known))
                    if supplementary:
                        ident=next(v[1] for v in node if isinstance(v,tuple) and v[0]=="uuid")
                        fixed["additional route properties"].append((ident,supplementary))
                if kind not in ("segment","arc","generator","generator_version"):
                    fixed[kind].append(node)
            elif stack:
                stack[-1].append(node)
        elif stack:
            stack[-1].append(token)
    return {k:Counter(v) for k,v in fixed.items()},Counter(fill)


def _fixed_geometry(sections):
    """Match independent imports with fresh UUIDs; keep ordered geometry such as polygon points."""
    def canonical(node):
        if not isinstance(node,tuple):
            return node
        tag=node[0]
        fields=[canonical(x) for x in node[1:] if not(isinstance(x,tuple) and x[0] in ("uuid","tstamp","path","members"))]
        if tag in ("footprint","zone","group"):
            fields.sort(key=str)
        return tag,*fields
    result={}
    for tag,nodes in sections.items():
        if tag=="additional route properties":
            continue
        counts=Counter()
        for node,n in nodes.items():
            counts[canonical(node)]+=n
        result[tag]=counts
    return result


def _traces(board,pcb):
    result={}
    for t in board.GetTracks():
        kind=t.GetClass()
        if kind not in SECTIONS:
            continue
        coords=[tuple(t.GetStart()),tuple(t.GetEnd())]
        if kind=="PCB_ARC":
            arc=t if isinstance(t,pcb.PCB_ARC) else pcb.Cast_to_PCB_ARC(t)
            coords.append(tuple(arc.GetMid()))
        ends=sorted(coords[:2])
        layer={pcb.F_Cu:"F.Cu",pcb.B_Cu:"B.Cu"}.get(t.GetLayer(),board.GetLayerName(t.GetLayer()))
        key=(kind,t.GetNetname(),layer,t.GetWidth(),tuple(ends+coords[2:]),bool(t.IsLocked()))
        ident=t.m_Uuid.AsString()
        if ident in result:
            raise ValueError("Duplicate copper UUID in KiCad board")
        result[ident]=key
    return result


def _anchors(board):
    return sorted((fp.GetReference(),tuple(fp.GetPosition()),round(fp.GetOrientationDegrees()%360,5),fp.GetLayer(),fp.IsLocked(),
                   sorted((p.GetNumber(),p.GetNetname(),tuple(p.GetPosition()),tuple(p.GetLayerSet().Seq()),tuple(p.GetDrillSize())) for p in fp.Pads()))
                  for fp in board.GetFootprints())


def _coord(n):
    # KiCad's Altium reader quantizes mil/10000 to 10 nm.
    raw=n*2.54/10
    return int(math.copysign(math.floor(abs(raw)+.5),raw))*10


def _length(s):
    if not s.lower().endswith("mil"):
        raise ValueError("Unsupported Altium Board6 sheet-origin unit")
    return round(float(s[:-3])*25400)


def _raw_description(body,kind,nets,shift):
    if len(body)<SECTIONS[kind][2]+4:
        raise ValueError("Incomplete native copper record")
    layer,flags,flags2,net,polygon,component=struct.unpack_from("<BBBHHH",body)
    if layer not in (1,32) or flags2==2 or flags&2 or net>=len(nets) or polygon!=65535 or component!=65535:
        return None
    def point(x,y):
        return shift[0]+_coord(x),shift[1]-_coord(y)
    if kind=="PCB_TRACK":
        x0,y0,x1,y1=struct.unpack_from("<4i",body,13)
        coords=sorted((point(x0,y0),point(x1,y1)))
    else:
        x,y,r,a,b=struct.unpack_from("<iiidd",body,13)
        cx,cy=point(x,y)
        radius=_coord(r)
        sweep=(b-a)%360
        if sweep<.1:
            return None
        def at(angle):
            rad=math.radians(angle)
            return (round(cx+radius*math.cos(rad)),round(cy-radius*math.sin(rad)))
        coords=sorted((at(a),at(b)))+[at(a+sweep/2)]
    width=_coord(struct.unpack_from("<i",body,SECTIONS[kind][2])[0])
    return (kind,nets[net],"F.Cu" if layer==1 else "B.Cu",width,tuple(coords),not bool(flags&4))


def _similar(a,b,tol=NM_TOLERANCE):
    if a[:3]!=b[:3] or abs(a[3]-b[3])>10 or a[5]!=b[5]:
        return False
    ends=min(max(math.dist(x,y) for x,y in zip(a[4][:2],pair)) for pair in (b[4][:2],tuple(reversed(b[4][:2]))))
    return ends<=tol and (len(a[4])==2 or math.dist(a[4][2],b[4][2])<=tol)


def _compare(expected,observed):
    diff=Counter(expected)-Counter(observed)
    extra=Counter(observed)-Counter(expected)
    for key,n in diff.items():
        for _ in range(n):
            matches=[s for s,m in extra.items() if m and _similar(key,s)]
            if len(matches)!=1:
                raise ValueError(f"Reimported copper differs or is ambiguous on {key[1]} ({key[0]})")
            extra[matches[0]]-=1
    if any(extra.values()):
        raise ValueError("Independent native reimport contains unexpected extra routed copper")


def _native_index(source,board):
    with open_ole(source) as doc:
        info=next(properties(doc.openstream("Board6/Data").read()))
        nets=[r["NAME"] for r in properties(doc.openstream("Nets6/Data").read())]
        aux=board.GetDesignSettings().GetAuxOrigin()
        shift=(aux.x-_length(info.get("SHEETX","0mil")),aux.y+_length(info.get("SHEETY","0mil")))
        streams={}
        records=defaultdict(list)
        restricted=set()
        extended="ExtendedPrimitiveInformation/Data"
        if doc.exists(extended):
            for r in properties(doc.openstream(extended).read()):
                kind={"track":"PCB_TRACK","arc":"PCB_ARC"}.get(r.get("PRIMITIVEOBJECTID","").lower())
                if kind:
                    restricted.add((kind,int(r["PRIMITIVEINDEX"])))
        for kind,(section,kindid,_) in SECTIONS.items():
            if not doc.exists(section+"/Data"):
                continue
            data=bytearray(doc.openstream(section+"/Data").read())
            streams[kind]=data
            for index,(offset,body) in enumerate(native_records(data,kindid)):
                block=_raw_description(body,kind,nets,shift)
                if block:
                    records[(kind,block[1],block[2])].append((index,offset,block))
    return streams,records,shift,restricted


def _drc(path,folder,label):
    exe=Path(kicad_python()).with_name("kicad-cli.exe" if os.name=="nt" else "kicad-cli")
    exe=str(exe) if exe.exists() else (shutil.which("kicad-cli") or "kicad-cli")
    dest=folder/(label+".json")
    result=worker_process.run([exe,"pcb","drc","--format","json","--all-track-errors","-o",str(dest),str(path)],
                              capture_output=True,text=True,errors="replace",timeout=180)
    if result.returncode:
        raise RuntimeError(worker_process.failure_message(result.returncode,result.stderr+result.stdout))
    data=json.loads(dest.read_text("utf-8-sig"))
    def key(row):
        pos=sorted((round(float(v["pos"]["x"]),3),round(float(v["pos"]["y"]),3)) for v in row.get("items",[]) if "pos" in v)
        detail=row.get("description","")
        # KiCad orders the two operands of a short by the generated UUID. A
        # fresh import assigns new UUIDs even when all geometry is identical.
        if row.get("type")=="shorting_items":
            match=re.fullmatch(r"Items shorting two nets \(nets (.*?) and (.*?)\)",detail)
            if match:
                detail=tuple(sorted(match.groups()))
        return row.get("type"),row.get("severity"),detail,tuple(pos)
    violations=Counter(key(v) for v in data["violations"] if v["severity"] in ("error","warning"))
    opens=Counter(key(v) for v in data["unconnected_items"])
    return violations,opens


def _project_rules(path):
    pro=path.with_suffix(".kicad_pro")
    rules=path.with_suffix(".kicad_dru")
    data=json.loads(pro.read_text(encoding="utf-8-sig")) if pro.exists() else {}
    return data.get("net_settings"),data.get("board",{}).get("design_settings"),rules.read_bytes() if rules.exists() else None


def _native_width(width):
    raw=round(width/2.54)
    if not 0<raw<2**31 or abs(_coord(raw)-width)>10:
        raise ValueError("Requested width is outside the supported native grid")
    return raw


def _arc_values(points,shift):
    a,b,m=points
    x1,y1=b[0]-a[0],b[1]-a[1]
    x2,y2=m[0]-a[0],m[1]-a[1]
    det=2*(x1*y2-y1*x2)
    if det==0:
        raise ValueError("A native circular arc requires three distinct noncollinear points")
    d1,d2=x1*x1+y1*y1,x2*x2+y2*y2
    cx=a[0]+(d1*y2-d2*y1)/det
    cy=a[1]+(x1*d2-x2*d1)/det
    radius=math.hypot(cx-a[0],cy-a[1])
    angles=[math.degrees(math.atan2(cy-y,x-cx))%360 for x,y in (a,b,m)]
    start,end,mid=angles
    if (mid-start)%360>(end-start)%360:
        start,end=end,start
    if not .1<(end-start)%360<359.9:
        raise ValueError("Near-zero or full-circle arcs cannot roundtrip through this Altium importer")
    return round((cx-shift[0])/2.54),round((shift[1]-cy)/2.54),round(radius/2.54),start,end


def _regular_tail(layer):
    return bytes.fromhex("00000000000000000100000100000000" if layer=="F.Cu" else "0000000000000000ffff000100000000")


def _new_primitive(group,streams,index):
    """Use the regular v6 layouts observed on both outer layers of the licensed examples."""
    kind,net,layer=group
    # The known 49-byte regular track has one extra reserved zero before
    # the layer descriptor compared with the corresponding 60-byte arc.
    tail=_regular_tail(layer)
    templates=set()
    for _,offset,entry in index["PCB_TRACK",net,layer]:
        if entry[5]:
            continue
        data=streams["PCB_TRACK"]
        size=struct.unpack_from("<I",data,offset+1)[0]
        body=data[offset+5:offset+5+size]
        if size==49 and body[1:3]==b"\x0c\x00" and body[9:13]==b"\xff"*4 and body[33:]==tail:
            templates.add(bytes(body[:13]))
    if len(templates)!=1:
        raise ValueError(f"No unique regular v6 primitive template on {net} {layer}")
    header=templates.pop()
    if kind=="PCB_TRACK":
        return header+bytes(20)+tail
    arc_stream=streams.get("PCB_ARC")
    if arc_stream is None or any(len(body)!=60 for _,body in native_records(arc_stream,1)):
        raise ValueError("Native Arcs6 stream must have a recognized 60-byte record layout")
    return header+bytes(32)+tail[1:]


def _route_updates(old,edit,streams,index,shift,restricted):
    """Keep existing section indices stable, including for native auxiliary records."""
    removed=defaultdict(list)
    added=defaultdict(list)
    pairs=[]
    for uid,key in old.items():
        if uid not in edit:
            removed[key[:3]].append((uid,key))
        elif key!=edit[uid]:
            pairs.append((uid,key,edit[uid],"update"))
    for uid,key in edit.items():
        if uid not in old:
            added[key[:3]].append((uid,key))

    # A replaced KiCad path normally gets fresh UUIDs. Reuse its unlocked
    # source slots, never renumber a later record or its Altium annotations.
    for group in sorted(removed.keys()|added.keys()):
        gone=sorted(removed[group],key=lambda entry:entry[1][4])
        new=sorted(added[group],key=lambda entry:entry[1][4])
        if len(new)<len(gone):
            raise ValueError(f"Cannot delete or reindex native source slots on {group[1]} ({group[0]})")
        for (_,previous),(uid,following) in zip(gone,new):
            pairs.append((uid,previous,following,"reuse"))
        for uid,following in new[len(gone):]:
            pairs.append((uid,None,following,"append"))

    changed_nets={p[1:3] for _,p,_,_ in pairs if p is not None}
    anchors=defaultdict(set)
    for (kind,net,layer),rows in index.items():
        if kind!="PCB_TRACK":
            continue
        for _,offset,_ in rows:
            x1,y1,x2,y2=struct.unpack_from("<4i",streams[kind],offset+5+13)
            for x,y in ((x1,y1),(x2,y2)):
                anchors[(net,layer,(shift[0]+_coord(x),shift[1]-_coord(y)))].add((x,y))
    counts={k:sum(1 for _ in native_records(stream,SECTIONS[k][1])) for k,stream in streams.items()}
    count_updates={}
    changes=[]
    touched=set()
    claimed=set()
    for uid,key,new,action in pairs:
        kind,net,layer=new[:3]
        group=(kind,net,layer)
        if not net or new[5] or layer not in ("F.Cu","B.Cu") or (key and (key[5] or key[:3]!=group)):
            raise ValueError(f"Only unlocked routed copper on an existing outer layer and net can be edited ({net})")
        section,kindid,width_offset=SECTIONS[kind]
        data=streams.get(kind)
        if data is None:
            raise ValueError(f"No existing native stream for {kind}")
        if action=="append":
            if (net,layer) not in changed_nets:
                raise ValueError("New native traces require an edited unlocked route on the same net and layer")
            body=_new_primitive(group,streams,index)
            n=counts[kind]
            counts[kind]+=1
            count_updates[(section,"Header")]=struct.pack("<I",counts[kind])
            offset=len(data)
            data.extend(struct.pack("<BI",kindid,len(body))+body)
        else:
            matches=[(i,p) for i,p,record in index[group] if _similar(key,record)]
            if len(matches)!=1:
                raise ValueError(f"No unique unlocked native copper record matches {net} {kind}")
            n,offset=matches[0]
            size=struct.unpack_from("<I",data,offset+1)[0]
            body=data[offset+5:offset+5+size]
            tail=_regular_tail(layer)
            expected_tail=tail if kind=="PCB_TRACK" else tail[1:]
            if ((kind,n) in restricted or body[1:3]!=b"\x0c\x00" or body[9:13]!=b"\xff"*4
                    or body[width_offset+4:]!=expected_tail):
                raise ValueError(f"Altium record {section} #{n} has unsupported primitive flags, a group or extended copper properties")
        if (kind,n) in claimed:
            raise ValueError("Multiple KiCad items map to one Altium primitive")
        claimed.add((kind,n))
        positions_changed=key is None or key[4]!=new[4]
        if positions_changed and kind=="PCB_TRACK":
            a,b=new[4]
            if a==b:
                raise ValueError("Zero-length native tracks are unsupported")
            coords=[]
            for x,y in (a,b):
                choices=anchors[net,layer,(x,y)]
                raw=next(iter(choices)) if len(choices)==1 else (round((x-shift[0])/2.54),round((shift[1]-y)/2.54))
                coords.extend(raw)
            struct.pack_into("<4i",data,offset+5+13,*coords)
        elif positions_changed:
            struct.pack_into("<iiidd",data,offset+5+13,*_arc_values(new[4],shift))
        struct.pack_into("<i",data,offset+5+width_offset,_native_width(new[3]))
        change=dict(uuid=uid,operation=action,section=section,record=n,net=net,layer=layer,
                    before_width_mm=key[3]*1e-6 if key else None,after_width_mm=new[3]*1e-6)
        if positions_changed:
            change["before_endpoints_nm"]=key[4] if key else None
            change["after_endpoints_nm"]=new[4]
        changes.append(change)
        touched.add(kind)
    edits={(SECTIONS[k][0],"Data"):bytes(streams[k]) for k in touched}
    return changes,{**edits,**count_updates}


def _write(source,baseline,selected,target,folder):
    worker_process.prepare_kicad_worker()
    import pcbnew as pcb
    base_fixed,base_fill=_root_sections(baseline)
    edit_fixed,edit_fill=_root_sections(selected)
    rejected=[k for k in set(base_fixed)|set(edit_fixed) if base_fixed.get(k)!=edit_fixed.get(k)]
    if rejected:
        raise ValueError(f"Unsupported edits outside routed copper: {sorted(rejected)}")
    if base_fill!=edit_fill:
        raise ValueError("KiCad cached pours changed. Native Altium polygon regeneration or a verified equivalent is required before export")
    if _project_rules(baseline)!=_project_rules(selected):
        raise ValueError("Project design settings, net classes or custom rules changed")
    original=folder/"source"/baseline.name
    before_proof=import_pcb(source,original)
    native=pcb.LoadBoard(str(original))
    b=pcb.LoadBoard(str(baseline))
    e=pcb.LoadBoard(str(selected))
    old=_traces(b,pcb)
    edit=_traces(e,pcb)
    _compare(old.values(),_traces(native,pcb).values())
    if _anchors(b)!=_anchors(native):
        raise ValueError("Baseline component/pad placements or pin nets disagree with original PcbDoc")
    streams,index,shift,restricted=_native_index(source,native)
    changes,edits=_route_updates(old,edit,streams,index,shift,restricted)
    output=folder/"native"/target.name
    output.parent.mkdir()
    if edits:
        witness=rewrite_streams(source,output,edits)
    else:
        shutil.copy2(source,output)
        witness=dict(source_sha256=_sha(source),output_sha256=_sha(output),changed_streams=[])
    check=folder/"roundtrip"/selected.name
    after_proof=import_pcb(output,check)
    actual=pcb.LoadBoard(str(check))
    _compare(edit.values(),_traces(actual,pcb).values())
    if _anchors(actual)!=_anchors(native):
        raise ValueError("Native writeback changed unrelated footprints or pad assignments")
    expected_counts=dict(before_proof["converted"])
    expected_counts["segments"]+=sum(key[0]=="PCB_TRACK" for key in edit.values())-sum(key[0]=="PCB_TRACK" for key in old.values())
    expected_counts["arcs"]+=sum(key[0]=="PCB_ARC" for key in edit.values())-sum(key[0]=="PCB_ARC" for key in old.values())
    if expected_counts!=after_proof["converted"]:
        raise ValueError("Native writeback changed unrelated geometry counts, lock counts, layers or bounds")
    roundtrip_fixed,after_fill=_root_sections(check)
    native_fixed,before_fill=_root_sections(original)
    expected_fixed=_fixed_geometry(base_fixed)
    if expected_fixed!=_fixed_geometry(native_fixed) or expected_fixed!=_fixed_geometry(roundtrip_fixed):
        raise ValueError("Baseline, original native or edited native differ on non-routing board geometry")
    if _project_rules(original)!=_project_rules(baseline) or _project_rules(check)!=_project_rules(selected):
        raise ValueError("Native reimport and selected KiCad project settings differ")
    if before_fill!=after_fill or edit_fill!=after_fill:
        raise ValueError("Native PCB reimport has different stored polygon fill geometry")
    def raw_opens(board):
        board.BuildConnectivity()
        return board.GetConnectivity().GetUnconnectedCount(False)
    original_raw,selected_raw,native_raw=map(raw_opens,(native,e,actual))
    if selected_raw!=native_raw or native_raw>original_raw:
        raise ValueError(f"Native copper has a new or different raw open count: {original_raw}/{selected_raw}/{native_raw} original/selected/native")
    pre,preopens=_drc(original,folder,"source-drc")
    post,postopens=_drc(check,folder,"roundtrip-drc")
    desired,desired_opens=_drc(selected,folder,"selected-drc")
    if post-pre or desired-pre or post!=desired or postopens-preopens or postopens!=desired_opens:
        raise ValueError(f"Native reread worsens DRC or differs from selected connectivity: {sum((post-pre).values())} new native findings, {sum((desired-pre).values())} new selected findings, {sum((post-desired).values())}/{sum((desired-post).values())} differing native/selected findings; {sum(preopens.values())}/{sum(desired_opens.values())}/{sum(postopens.values())} source/selected/native opens")
    result=dict(status="pass",format="Altium Designer binary PcbDoc",source=str(source),output=str(target),
                source_sha256=_sha(source),output_sha256=_sha(output),edits=changes,streams=witness,
                roundtrip=dict(geometry_matches_selected=True,coarse_nm_tolerance=NM_TOLERANCE,
                               source_drc_findings=sum(pre.values()),selected_drc_findings=sum(desired.values()),native_reread_drc_findings=sum(post.values()),
                               new_drc_findings=sum((post-pre).values()),source_opens=sum(preopens.values()),selected_opens=sum(desired_opens.values()),native_reread_opens=sum(postopens.values()),
                               source_raw_opens=original_raw,selected_raw_opens=selected_raw,native_reread_raw_opens=native_raw,
                               stored_pours_preserved=True,selected_pours_unchanged=True),
                limitations=["Verified by KiCad's independent Altium importer and KiCad DRC. Native Altium Designer DRC was not run.",
                             "Unlocked outer-layer straight tracks and circular arcs support validated centerline and width changes, slot reuse and regular v6 record appends. Refilled pours, vias, net/layer swaps, and deleting source slots require separate native translation."])
    publish_new(output,target)
    return result


def write_pcb(source,baseline,selected,target):
    source,baseline,selected=[Path(p).resolve(strict=True) for p in (source,baseline,selected)]
    target=Path(target).resolve()
    if source.suffix.lower()!=".pcbdoc" or target.suffix.lower()!=".pcbdoc" or target.exists():
        raise ValueError("Native output must be a new PcbDoc distinct from the input")
    target.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent,prefix="altium-write-") as tmp:
        folder=Path(tmp)
        report=folder/"proof.json"
        staged=folder/"verified"/target.name
        staged.parent.mkdir()
        inputs={p:_sha(p) for p in (source,baseline,selected)}
        project_inputs={p.with_suffix(ext) for p in (baseline,selected) for ext in (".kicad_pro",".kicad_dru")}
        rules_hashes={p:_sha(p) if p.exists() else None for p in project_inputs}
        cmd=[kicad_python(),"-X","faulthandler",str(Path(__file__).resolve()),"--worker",*[str(p) for p in (source,baseline,selected,staged,folder,report)]]
        proc=worker_process.run(cmd,capture_output=True,text=True,errors="replace",timeout=900)
        if proc.returncode or not report.is_file():
            raise RuntimeError(worker_process.failure_message(proc.returncode,proc.stderr+proc.stdout))
        result=json.loads(report.read_text())
        if (result["source_sha256"]!=inputs[source] or result["output_sha256"]!=_sha(staged)
                or any(_sha(p)!=value for p,value in inputs.items())
                or any((_sha(p) if p.exists() else None)!=value for p,value in rules_hashes.items())):
            raise ValueError("Input or verified native board changed during writeback")
        result["output"]=str(target)
        publish_new(staged,target)
        return result


if __name__=="__main__":
    if len(sys.argv)==8 and sys.argv[1]=="--worker":
        paths=[Path(s) for s in sys.argv[2:]]
        paths[-1].write_text(json.dumps(_write(*paths[:-1]),indent=2),encoding="utf-8")
    else:
        print(json.dumps(write_pcb(*sys.argv[1:]),indent=2))
