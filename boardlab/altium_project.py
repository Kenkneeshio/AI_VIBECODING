"""Stage native Altium documents, run the existing design flow, and publish verified copies."""
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import tempfile


EXTENSIONS = {".prjpcb", ".pcbdoc", ".schdoc"}
SECTION = re.compile(r"^\s*\[([^\]]+)\]\s*$")
DOC_PATH = re.compile(r"^(\s*DocumentPath\s*=\s*)(.*?)(\s*)$", re.I)


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for part in iter(lambda: stream.read(1024*1024), b""):
            h.update(part)
    return h.hexdigest()


def _member(root, name):
    relative=PureWindowsPath(name)
    if relative.is_absolute() or relative.drive or relative.root or ".." in relative.parts or not relative.parts:
        raise ValueError(f"Invalid staged document path: {name}")
    path=(root/Path(*relative.parts)).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError(f"Document escapes the run directory: {name}")
    return path


def _manifest(source):
    data = source.read_bytes()
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        encoding = "utf-16"
    elif data.startswith(b"\xef\xbb\xbf"):
        encoding = "utf-8-sig"
    else:
        try:
            data.decode("utf-8")
            encoding = "utf-8"
        except UnicodeDecodeError:
            encoding = "cp1252"
    lines = data.decode(encoding).splitlines(keepends=True)
    fields = []
    section = ""
    for index,line in enumerate(lines):
        header = SECTION.fullmatch(line.rstrip("\r\n"))
        if header:
            section = header[1]
            continue
        match = DOC_PATH.fullmatch(line.rstrip("\r\n"))
        if re.fullmatch(r"Document\d+", section, re.I) and match and match[2]:
            fields.append((index, match[2].strip().strip('"')))
    if not fields:
        raise ValueError(f"{source.name} contains no Altium DocumentPath entries")
    return lines, encoding, fields


def _snapshot(source, folder, evidence):
    folder.mkdir()
    if source.suffix.lower() == ".prjpcb":
        lines,encoding,fields = _manifest(source)
    elif source.suffix.lower() == ".schdoc":
        from altium_schematic import discover_sheets
        fields = [(None,os.path.relpath(sheet,source.parent)) for sheet in discover_sheets(source)]
    else:
        fields = [(None, source.name)]
    # Keep the relative tree between sheets, including sibling directories reached through "..".
    relative_designs = [(source.parent/Path(*PureWindowsPath(raw).parts)).resolve().parent for _,raw in fields
                        if not PureWindowsPath(raw).is_absolute() and PureWindowsPath(raw).suffix.lower() in EXTENSIONS]
    common = Path(os.path.commonpath([source.parent,*relative_designs]))
    project_dir = folder/source.parent.relative_to(common)
    project_dir.mkdir(exist_ok=True,parents=True)
    evidence["entry"] = (project_dir/source.name).relative_to(folder).as_posix()
    documents = []
    changed = False
    for index,raw in fields:
        windows = PureWindowsPath(raw)
        path = (source.parent/Path(*windows.parts)).resolve()
        primary = path.suffix.lower() in {".pcbdoc", ".schdoc"}
        if not path.is_file():
            if primary:
                raise ValueError(f"Altium design document is missing: {raw}")
            evidence["unavailable_references"].append(raw)
            continue
        relative = (path.relative_to(common) if path.is_relative_to(common)
                    else Path("_linked")/hashlib.sha256(str(path.parent).encode()).hexdigest()[:12]/path.name)
        staged = folder/relative
        staged.parent.mkdir(parents=True,exist_ok=True)
        if not staged.exists():
            shutil.copy2(path,staged)
            documents.append(staged)
            evidence["files"].append({"document":raw,"staged":relative.as_posix(),"sha256":digest(staged)})
        # Preserve already-local relative references and the source manifest's original encoding and newlines.
        if index is not None and (windows.is_absolute() or not path.is_relative_to(common)):
            original = lines[index]
            lines[index] = original.replace(raw,str(PureWindowsPath(os.path.relpath(staged,project_dir))),1)
            changed = True
    if source.suffix.lower() == ".prjpcb":
        dest = project_dir/source.name
        if changed:
            dest.write_bytes("".join(lines).encode(encoding))
        else:
            shutil.copy2(source,dest)
        evidence["manifest_relocated"] = changed
        evidence["staged_manifest_sha256"] = digest(dest)
    for name in ("LICENSE","LICENSE.md","COPYING","NOTICE"):
        path = source.parent/name
        if path.is_file() and not (project_dir/name).exists():
            shutil.copy2(path,project_dir/name)
    return documents


def _pick(docs, choice, directory, label):
    if choice is not None:
        matched = [d for d in docs if choice.casefold() in (Path(os.path.relpath(d,directory)).as_posix().casefold(),
                   d.name.casefold())]
        if len(matched) != 1:
            raise ValueError(f"altium.{label} must identify one listed document: {choice}")
        return matched[0]
    if len(docs) == 1: return docs[0]
    if not docs: return None
    if label == "root_sheet":
        from altium_schematic import select_root
        return select_root(docs)
    raise ValueError("Multiple PCB documents. Set altium.board to one project-relative path: "+
                     ", ".join(Path(os.path.relpath(d,directory)).as_posix() for d in docs))


def prepare(source, output, stage, config, cli, live, report):
    if stage not in ("auto","schematic","placement","routing","verification"):
        raise ValueError(f"Invalid design stage: {stage}")
    options = config.pop("altium", {})
    if not isinstance(options,dict) or set(options)-{"board","root_sheet","write_back"}:
        raise ValueError("Altium options are board, root_sheet and write_back")
    if any(not isinstance(options[key],str) or not options[key].strip()
           for key in ("board","root_sheet") if key in options):
        raise ValueError("Altium document selectors must be nonempty project-relative paths")
    if "write_back" in options and type(options["write_back"]) is not bool:
        raise ValueError("altium.write_back must be a boolean")
    evidence = {"source":str(source),"source_sha256":digest(source),"files":[],"unavailable_references":[],
                "designer_drc":"not_run",
                "imports":{},"scope":"Electrical checks use the converted KiCad geometry and rules. "
                         "Altium Designer DRC was not run. Altium rule scopes, layer mapping, component models "
                         "and variant-specific behavior require review."}
    report["altium"] = evidence
    directory = output/"altium-source"
    converted = output/"altium-converted"
    converted.mkdir()
    live.emit("Reading Altium design",detail=source.name)
    docs = _snapshot(source,directory,evidence)
    project_dir = (directory/evidence["entry"]).parent
    boards = [p for p in docs if p.suffix.lower()==".pcbdoc"]
    sheets = [p for p in docs if p.suffix.lower()==".schdoc"]
    board = _pick(boards,options.get("board","").replace("\\","/") or None,project_dir,"board") if stage!="schematic" else None
    sheet = _pick(sheets,options.get("root_sheet","").replace("\\","/") or None,project_dir,"root_sheet")
    if not board and stage in ("placement","routing","verification"):
        raise ValueError(f"The {stage} stage requires an Altium PCB document")
    if not sheet and stage=="schematic":
        raise ValueError("The schematic stage requires a SchDoc")
    if not board and not sheet:
        raise ValueError("The selected input contains no supported design document")
    if board:
        from altium_pcb import import_pcb
        live.emit("Importing Altium PCB",detail=board.name)
        board_target = converted/(source.stem+".kicad_pcb")
        evidence["imports"]["pcb"] = import_pcb(board,board_target)
        evidence["board_source"] = board.relative_to(directory).as_posix()
    if sheet:
        from altium_schematic import import_schematic
        live.emit("Importing Altium schematic",detail=sheet.name)
        sch_target = converted/(source.stem+".kicad_sch")
        evidence["imports"]["schematic"] = import_schematic(sheet,sch_target,cli=cli,sheets=sheets,
                  project=project_dir/source.name if source.suffix.lower()==".prjpcb" else None)
        evidence["schematic_source"] = sheet.relative_to(directory).as_posix()
    if board and sheet:
        from altium_links import compare_project
        live.emit("Comparing schematic pins with Altium PCB pads")
        evidence["pin_comparison"] = compare_project(sch_target,board_target,cli)
    evidence["converted_sha256"]={p.name:digest(p) for p in converted.iterdir()
                                 if p.is_file() and p.suffix in (".kicad_sch",".kicad_pcb")}
    config.setdefault("mode","optimize" if any(k in config for k in ("optimizer","placement","routing","schematic","variants")) else "analyze")
    config.setdefault("required",["layout"] if board else [])
    analyses = config.setdefault("analyses",{})
    if "spice" not in config["required"]:
        analyses.setdefault("spice",False)
    # Native write-back can preserve existing trace endpoints and connectivity during a width sweep.
    if config.get("optimizer",{}).get("width_steps_mm"):
        config["optimizer"].setdefault("width_mode","in_place")
    for solver,field in (("spice","netlist"),("xyce","netlist"),("ltspice","model_dir")):
        spec = analyses.get(solver)
        if isinstance(spec,dict) and spec.get(field):
            spec[field] = str((source.parent/spec[field]).resolve())
    evidence["write_back_requested"] = options.get("write_back",config["mode"]=="optimize")
    (output/"altium-import.json").write_text(json.dumps(evidence,indent=2,default=str),encoding="utf-8")
    return board_target if board else sch_target


def publish(output,report,cli,live=None,*,destination=None,edits=None):
    evidence = report["altium"]
    if not evidence["write_back_requested"]: return
    native = Path(evidence["source"])
    selected = output/report["selected"]
    originals = output/"altium-source"
    selected_folder = selected.parent
    baseline = output/"baseline"
    destination = Path(destination) if destination else output/"altium-output"
    if live:live.emit("Verifying native Altium output",detail=native.name)
    result = {"status":"error","documents":{}}
    evidence["write_back"] = result
    try:
        if destination.exists():
            raise FileExistsError(f"Choose a new native output directory: {destination}")
        if destination.is_relative_to(originals):
            raise ValueError("The native output must be outside the archived inputs")
        destination.parent.mkdir(parents=True,exist_ok=True)
        if evidence.get("staged_manifest_sha256") and digest(_member(originals,evidence["entry"]))!=evidence["staged_manifest_sha256"]:
            raise ValueError("The archived Altium manifest changed after import")
        for item in evidence["files"]:
            if digest(_member(originals,item["staged"]))!=item["sha256"]:
                raise ValueError(f"Archived source changed after import: {item['staged']}")
        with tempfile.TemporaryDirectory(prefix="altium-publish-",dir=destination.parent) as scratch:
            package = Path(scratch)/"package"
            shutil.copytree(originals,package)
            for role,key,suffix in (("pcb","board_source",".kicad_pcb"),("schematic","schematic_source",".kicad_sch")):
                if key not in evidence: continue
                relative = Path(evidence[key])
                source_file=_member(originals,evidence[key])
                package_file=_member(package,evidence[key])
                base = baseline/(native.stem+suffix)
                candidate = edits.get(role,base) if edits is not None else selected_folder/base.name
                if not candidate.is_file() or not base.is_file():
                    raise ValueError(f"Missing {role} comparison artifact")
                if digest(base)!=evidence["converted_sha256"][base.name]:
                    raise ValueError(f"Converted baseline changed after import: {base.name}")
                if role=="schematic":
                    for name,checksum in evidence["converted_sha256"].items():
                        if Path(name).suffix==".kicad_sch" and name!=base.name:
                            child=_member(candidate.parent,name)
                            if not child.is_file() or digest(child)!=checksum:
                                raise ValueError(f"Native write-back does not cover edits to child sheet {name}")
                if digest(base)==digest(candidate):
                    result["documents"][role] = {"status":"unchanged","file":relative.as_posix(),"sha256":digest(package_file)}
                    continue
                # A writer only receives fresh destinations. Publish the whole package after every check succeeds.
                saved = Path(scratch)/"changes"/relative
                saved.parent.mkdir(parents=True,exist_ok=True)
                if role == "pcb":
                    from altium_writeback import write_pcb
                    proof = write_pcb(source_file,base,candidate,saved)
                else:
                    from altium_schematic import write_schematic
                    proof = write_schematic(source_file,base,candidate,saved,cli=cli)
                if not saved.is_file(): raise RuntimeError(f"{role} writer did not produce {relative.name}")
                for path_field in ("output","target"):
                    if proof.get(path_field)==str(saved):
                        proof[path_field]=str(destination/relative)
                os.replace(saved,package_file)
                checksum=digest(package_file)
                result["documents"][role] = {"status":"unchanged" if checksum==digest(source_file) else "verified",
                                              "file":relative.as_posix(),"sha256":checksum,"verification":proof}
            if not _member(package,evidence["entry"]).is_file():
                raise ValueError("The package lacks its native entry document")
            result["status"] = "verified" if any(d["status"]=="verified" for d in result["documents"].values()) else "unchanged"
            entry=destination/evidence["entry"]
            result["selected"] = entry.relative_to(output).as_posix() if entry.is_relative_to(output) else str(entry)
            if edits is not None:
                evidence_path=package/"BoardLab-writeback.json"
                index=1
                while evidence_path.exists():
                    index+=1
                    evidence_path=package/f"BoardLab-writeback-{index}.json"
                result["verification_file"]=str(destination/evidence_path.name)
                evidence_path.write_text(json.dumps(result,indent=2,default=str),encoding="utf-8")
            os.rename(package,destination)
        report["selected_altium"] = result["selected"]
    except Exception as exc:
        result["status"]="error"
        result.pop("selected",None)
        result.pop("verification_file",None)
        result["error"] = str(exc)
        report["analysis_status"] = report["status"]
        report["status"] = "needs_review"
    if live:live.emit("Altium output "+result["status"],detail=result.get("error",result.get("selected","")))


def write_selected(run_dir, destination, *, pcb=None, schematic=None, cli=None):
    """Apply explicitly selected KiCad edits to the archived native sources from a BoardLab import."""
    run_dir=Path(run_dir).resolve(strict=True)
    destination=Path(destination).resolve()
    report=json.loads((run_dir/"report.json").read_text(encoding="utf-8"))
    evidence=report.get("altium")
    if not evidence or not report.get("selected") or not evidence.get("converted_sha256"):
        raise ValueError("Select a completed BoardLab Altium import containing the converted file hashes")
    edits={}
    for role,doc,suffix,key in (("pcb",pcb,".kicad_pcb","board_source"),("schematic",schematic,".kicad_sch","schematic_source")):
        if doc is None:continue
        if key not in evidence:raise ValueError(f"The import contains no {role}")
        path=Path(doc).resolve(strict=True)
        if path.suffix.lower()!=suffix:raise ValueError(f"Expected an edited {suffix} file")
        edits[role]=path
    if not edits:raise ValueError("Supply an edited KiCad board or schematic")
    evidence["write_back_requested"]=True
    # This is a new publication. The saved run and its measured engineering status stay intact.
    report.pop("selected_altium",None)
    publish(run_dir,report,cli,destination=destination,edits=edits)
    proof=evidence["write_back"]
    if proof["status"]=="error":raise ValueError(proof["error"])
    return proof


if __name__=="__main__":
    import argparse
    import sys
    import worker_process
    parser=argparse.ArgumentParser(description=write_selected.__doc__)
    parser.add_argument("--run",type=Path,required=True)
    parser.add_argument("--out",type=Path,required=True)
    parser.add_argument("--pcb",type=Path)
    parser.add_argument("--schematic",type=Path)
    args=parser.parse_args()
    try:
        worker_process.prepare_kicad_worker()
        cli=Path(sys.executable).with_name("kicad-cli.exe" if os.name=="nt" else "kicad-cli")
        proof=write_selected(args.run,args.out,pcb=args.pcb,schematic=args.schematic,cli=cli)
        print(json.dumps(proof,indent=2,default=str))
    except (OSError,ValueError,RuntimeError,KeyError) as error:
        print(f"Altium export failed: {error}",file=sys.stderr)
        raise SystemExit(2)
