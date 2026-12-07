"""Import binary Altium Designer PCBs through KiCad's native PCB I/O plugin."""
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import sys
import tempfile

from altium_ole import open_ole
import worker_process


def _sha(path):
    dig=hashlib.sha256()
    with open(path,"rb") as stream:
        for chunk in iter(lambda:stream.read(1024*1024),b""):
            dig.update(chunk)
    return dig.hexdigest()


def native_records(data,kind):
    at=0
    while at<len(data):
        if at+5>len(data) or data[at]!=kind:
            raise ValueError("Malformed Altium binary primitive record")
        n=struct.unpack_from("<I",data,at+1)[0]
        end=at+5+n
        if end>len(data) or not n:
            raise ValueError("Truncated Altium binary primitive")
        yield at,data[at+5:end]
        at=end


def properties(data,prefix=0):
    pos=0
    while pos<len(data):
        pos+=prefix
        if pos+4>len(data):
            raise ValueError("Malformed Altium property block")
        size=struct.unpack_from("<I",data,pos)[0]
        end=pos+4+size
        if end>len(data):
            raise ValueError("Truncated Altium property block")
        record=data[pos+4:end].rstrip(b"\0").decode("cp1252",errors="replace")
        yield dict(pair.split("=",1) for pair in record.split("|") if "=" in pair)
        pos=end


def source_geometry(path):
    with open_ole(path) as doc:
        dirs=doc.listdir()
        if not doc.exists(["Board6","Data"]):
            raise ValueError("PcbDoc has no native Board6 data")
        counts={parts[0]:int.from_bytes(doc.openstream(parts).read(4),"little")
                for parts in dirs if len(parts)==2 and parts[1]=="Header" and doc.get_size(parts)==4}
        locks={}
        for section,kind in (("Tracks6",4),("Arcs6",1)):
            if doc.exists([section,"Data"]):
                records=list(native_records(doc.openstream([section,"Data"]).read(),kind))
                if len(records)!=counts.get(section):
                    raise ValueError(f"{section} header count differs from actual primitive records")
                locks[section]=sum(not(body[1]&4) for _,body in records)
        components=list(properties(doc.openstream(["Components6","Data"]).read())) if doc.exists(["Components6","Data"]) else []
        locks["Components6"]=sum(r.get("LOCKED")=="TRUE" for r in components)
        names=[r.get("SOURCEDESIGNATOR",r.get("DESIGNATOR","")) for r in components]
        rules=list(properties(doc.openstream(["Rules6","Data"]).read(),2)) if doc.exists(["Rules6","Data"]) else []
        return dict(sha256=_sha(path),bytes=Path(path).stat().st_size,container="OLE Compound File",
                    section_records=counts,stream_count=len(dirs),locked_records=locks,
                    component_references=sorted(n for n in names if n),
                    rule_kinds=dict(Counter(r.get("RULEKIND","unknown") for r in rules)),rule_count=len(rules))


def _counts(board,pcb):
    fps=list(board.GetFootprints())
    tracks=list(board.GetTracks())
    drawings=list(board.GetDrawings())
    zones=list(board.Zones())
    track_types=Counter(t.GetClass() for t in tracks)
    pads=list(board.GetPads())
    bbox=board.GetBoardEdgesBoundingBox()
    classes=dict(footprints=fps,pads=pads,tracks=tracks,graphics=drawings,zones=zones)
    return dict(footprints=len(fps),pads=len(pads),segments=track_types["PCB_TRACK"],arcs=track_types["PCB_ARC"],
                vias=track_types["PCB_VIA"],zones=len(zones),board_graphics=len(drawings),
                nets=sorted({p.GetNetname() for p in [*pads,*tracks,*zones] if p.GetNetname()}),
                refs=sorted(f.GetReference() for f in fps),
                locked={name:sum(x.IsLocked() for x in values) for name,values in classes.items()},
                copper_layers=[board.GetLayerName(layer) for layer in board.GetEnabledLayers().CuStack()],
                edge_bbox_mm=[pcb.ToMM(v) for v in (bbox.GetLeft(),bbox.GetTop(),bbox.GetRight(),bbox.GetBottom())])


def _worker(source,target,report):
    worker_process.prepare_kicad_worker()
    import pcbnew as pcb
    from headless_runtime import report_optional_altium_layers
    fmt=pcb.PCB_IO_MGR.ALTIUM_DESIGNER
    actual=pcb.PCB_IO_MGR.FindPluginTypeFromBoardPath(str(source))
    if actual!=fmt:
        raise ValueError("KiCad did not recognize this file as an Altium Designer PCB")
    with report_optional_altium_layers() as messages:
        board=pcb.LoadBoard(str(source),fmt)
    if board is None:
        raise ValueError("Native Altium load returned no board")
    before=_counts(board,pcb)
    if not any(before[k] for k in ("footprints","segments","arcs","vias","zones","board_graphics")):
        raise ValueError("Native import returned an empty board")
    if not pcb.SaveBoard(str(target),board):
        raise ValueError("KiCad could not serialize the imported PCB")
    reread=pcb.LoadBoard(str(target),pcb.PCB_IO_MGR.KICAD_SEXP)
    after=_counts(reread,pcb)
    if before!=after:
        raise ValueError("Native KiCad round trip changed the imported object counts, layers, nets, locks or bounds")
    proof=dict(tool="KiCad PCB_IO_MGR.ALTIUM_DESIGNER",version=pcb.GetBuildVersion(),
               plugin_name=pcb.PCB_IO_MGR.ShowType(fmt),plugin_id=int(fmt),converted=after,
               serialized_readback_verified=True,optional_layer_notices=len(messages))
    report.write_text(json.dumps(proof,indent=2),encoding="utf-8")


def kicad_python():
    exe=Path(sys.executable)
    binary="kicad-cli.exe" if os.name=="nt" else "kicad-cli"
    if exe.with_name(binary).is_file() or os.name!="nt":
        return str(exe)
    path=Path(os.environ.get("BOARDLAB_KICAD_PYTHON","C:/Program Files/KiCad/9.0/bin/python.exe"))
    return str(path.resolve(strict=True))


def publish_new(source,target):
    if os.name=="nt":
        os.rename(source,target)
    else:
        os.link(source,target)


def import_pcb(source,target):
    source=Path(source).resolve(strict=True)
    target=Path(target).resolve()
    if source.suffix.lower()!=".pcbdoc" or target.suffix.lower()!=".kicad_pcb" or target.exists():
        raise ValueError("Require an existing binary .PcbDoc and a new .kicad_pcb target")
    source_stats=source_geometry(source)
    target.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent,prefix="altium-import-") as scratch:
        out=Path(scratch)/target.name
        report=Path(scratch)/"import.json"
        proc=worker_process.run([kicad_python(),"-X","faulthandler",str(Path(__file__).resolve()),"--worker",str(source),str(out),str(report)],
                                capture_output=True,text=True,errors="replace",timeout=300)
        if proc.returncode or not report.is_file():
            raise RuntimeError(worker_process.failure_message(proc.returncode,proc.stderr+proc.stdout))
        result=json.loads(report.read_text())
        result.update(source=source_stats,source_path=str(source),output=str(target),output_sha256=_sha(out),
                      diagnostics=list(dict.fromkeys(s for s in proc.stderr.splitlines() if s.strip() and not s.startswith("Adding duplicate image handler"))),
                      limitations=["Source primitive counts include Altium footprint and graphic primitives; they need not equal KiCad routed track counts.",
                                   "KiCad translates supported layers and primitives. Check unmapped layer descriptors, board rules, models, fonts, pours and padstacks before release."])
        if _sha(source)!=source_stats["sha256"]:
            raise RuntimeError("PcbDoc changed during import")
        companions=[out.with_suffix(ext) for ext in (".kicad_pro",".kicad_dru") if out.with_suffix(ext).is_file()]
        if any(target.with_suffix(p.suffix).exists() for p in companions):
            raise FileExistsError("A generated project or design-rules sidecar already exists at the import target")
        project=out.with_suffix(".kicad_pro")
        if project.is_file():
            values=json.loads(project.read_text(encoding="utf-8-sig"))
            net=values.get("net_settings",{})
            result["project_settings"]=dict(classes=net.get("classes",[]),netclass_patterns=net.get("netclass_patterns"),
                                          design_rules=values.get("board",{}).get("design_settings",{}).get("rules",{}),
                                          rule_scope="Effective KiCad project values, including defaults; native rule priority and scoped rule expressions require separate review.")
        result["sidecars"]=[dict(path=str(target.with_suffix(p.suffix)),sha256=_sha(p)) for p in companions]
        published=[]
        try:
            for p in companions:
                dest=target.with_suffix(p.suffix)
                publish_new(p,dest)
                published.append(dest)
            publish_new(out,target)
        except OSError:
            for dest in published:
                dest.unlink(missing_ok=True)
            raise
    return result


if __name__=="__main__":
    if len(sys.argv)==5 and sys.argv[1]=="--worker":
        _worker(*(Path(s) for s in sys.argv[2:]))
    else:
        print(json.dumps(import_pcb(*sys.argv[1:]),indent=2))
