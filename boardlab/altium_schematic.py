"""Read placed Altium schematics into editable KiCad 9 sheets and verify their native netlist."""
from collections import Counter
import hashlib
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import xml.etree.ElementTree as ET

from altium_ole import open_ole
from worker_process import run

READER_COMMIT = "8be18f0ea68754f32112c35cea5157d3f614c695"
READER_ZIP = Path(__file__).resolve().parent / "vendor/altium/schdoc-reader-8be18f0.zip"
if hashlib.sha256(READER_ZIP.read_bytes()).hexdigest() != "c9799e2fb77b778f53636ac03175fd14414fe8a7f0f6ca526df4bac5044e4371":
    raise RuntimeError("Bundled schematic reader failed its digest check")
if str(READER_ZIP) not in sys.path:
    sys.path.insert(0, str(READER_ZIP))
from boardlab_altium import sexpr as sx
from boardlab_altium.altium import design, model, records, sheets as writer, variants

records._ole = open_ole
CFB_MAGIC = bytes.fromhex("d0cf11e0a1b11ae1")
PASSIVE_VALUE = re.compile(r"(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+|[A-Za-zµΩ]+\d*)?")


def _project_settings(path):
    if path is None:
        return {}
    from altium_project import _manifest
    lines, _, documents = _manifest(Path(path))
    settings = {"DOCUMENTPATH": [name for _, name in documents]}
    for line in lines:
        key, sep, value = line.partition("=")
        if sep and key.strip().upper() in ("HIERARCHYMODE", "CHANNELDESIGNATORFORMATSTRING"):
            settings.setdefault(key.strip().upper(), []).append(value.strip())
    return settings


design._prjpcb = _project_settings


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _cli(path):
    candidates = [path, os.environ.get("BOARDLAB_KICAD_CLI"), shutil.which("kicad-cli"),
                  Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "KiCad/9.0/bin/kicad-cli.exe"]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return str(Path(candidate).resolve())
    raise RuntimeError("KiCad CLI is required to reopen and verify the converted schematic")


def _framed(data):
    offset = 0
    while offset < len(data):
        if offset + 4 > len(data):
            raise ValueError("Truncated Altium FileHeader frame")
        n = int.from_bytes(data[offset:offset + 3], "little")
        end = offset + 4 + n
        if not n or end > len(data):
            raise ValueError("Invalid Altium FileHeader record length")
        yield data[offset + 3], data[offset + 4:end]
        offset = end


def _load(source):
    with source.open("rb") as f:
        magic = f.read(8)
    if magic == CFB_MAGIC:
        with open_ole(source) as ole:
            data = ole.openstream("FileHeader").read()
        frames = _framed(data)
        first = next(frames, None)
        if not first or first[0] or b"schematic capture" not in first[1].lower():
            raise ValueError(f"{source.name} lacks an Altium schematic capture header")
        for _ in frames:
            pass
    sheet = model.load_sheet(source)
    if not (sheet.parts or sheet.sheet_symbols or sheet.wires or sheet.graphics or sheet.ports):
        raise ValueError(f"{source.name} contains no recognized schematic objects")
    return sheet


def _name(name):
    result = Path(name.replace("\\", "/")).name
    return (result if Path(result).suffix else result + ".SchDoc").casefold()


def _graph(paths):
    loaded = {}
    for path in dict.fromkeys(Path(p).resolve(strict=True) for p in paths):
        if path.suffix.casefold() != ".schdoc":
            raise ValueError(f"Expected SchDoc, got {path.name}")
        key = _name(path.name)
        if key in loaded:
            raise ValueError(f"Ambiguous duplicate Altium sheet filename: {path.name}")
        loaded[key] = _load(path)
    links = {key: [_name(sym.file_name) for sym in sheet.sheet_symbols] for key, sheet in loaded.items()}
    roots = set(loaded).difference(child for children in links.values() for child in children)
    if len(roots) != 1:
        raise ValueError("Altium sheet hierarchy requires a single root; check independent sheets or a cycle")
    root = roots.pop()
    seen = set()
    def visit(key, stack):
        if key not in loaded:
            raise ValueError(f"Missing Altium sheet: {key}")
        if key in stack:
            raise ValueError(f"Cyclic Altium sheet hierarchy at {key}")
        if key not in seen:
            for child in links[key]:
                visit(child, stack | {key})
            seen.add(key)
    visit(root, set())
    if seen != set(loaded):
        raise ValueError("Supplied Altium sheets contain an unreachable hierarchy")
    return root, loaded


def select_root(sheets):
    """Resolve one complete source hierarchy. All supplied files must participate."""
    root, loaded = _graph(sheets)
    return loaded[root].path


def discover_sheets(source):
    """List root and referenced files relative to the saved source. Cycles/missing links refuse."""
    source = Path(source).resolve(strict=True)
    pending, visited = [source], {}
    while pending:
        path = pending.pop()
        if path in visited:
            continue
        sheet = _load(path)
        visited[path] = sheet
        for symbol in sheet.sheet_symbols:
            name = symbol.file_name.replace("\\", "/")
            if not Path(name).suffix:
                name += ".SchDoc"
            dep = (path.parent / name).resolve()
            if not dep.is_relative_to(source.parent) or not dep.is_file():
                raise ValueError(f"Unresolved sheet '{name}' in {path.name}; supply every dependency with sheets=")
            pending.append(dep)
    paths = list(visited)
    _graph(paths)
    return paths


def _libraries(files, directory):
    """Give every sheet its own immutable symbol collection, including rotated Altium part geometries."""
    table = sx.make("sym_lib_table", sx.make("version", 7))
    outputs = []
    for i, path in enumerate(files, 1):
        doc = sx.parse(path.read_text(encoding="utf-8"))
        groups = {}
        remap = {}
        for symbol in sx.children(sx.child(doc, "lib_symbols"), "symbol"):
            original = symbol[1]
            nick, name = original.split(":", 1)
            nick = f"{nick}_{i}"
            qualified = f"{nick}:{name}"
            remap[original] = qualified
            symbol[1] = qualified
            groups.setdefault(nick, []).append([symbol[0], name, *symbol[2:]])
        for instance in sx.children(doc, "symbol"):
            lib = sx.child(instance, "lib_id")
            lib[1] = remap[lib[1]]
        for nick, symbols in groups.items():
            filename = nick + ".kicad_sym"
            library = sx.make("kicad_symbol_lib", sx.make("version", 20241209),
                              sx.make("generator", "boardlab"), *symbols)
            (directory / filename).write_text(sx.dumps(library), encoding="utf-8")
            outputs.append(filename)
            table.append(sx.make("lib", sx.make("name", nick), sx.make("type", "KiCad"),
                                 sx.make("uri", "${KIPRJMOD}/" + filename), sx.make("options", ""),
                                 sx.make("descr", "Placed Altium symbols")))
        path.write_text(sx.dumps(doc), encoding="utf-8")
    (directory / "sym-lib-table").write_text(sx.dumps(table), encoding="utf-8")
    return outputs


def _xml(schematic, cli, timeout):
    with tempfile.TemporaryDirectory() as temporary:
        output = Path(temporary) / "circuit.xml"
        invocation = run([_cli(cli), "sch", "export", "netlist", "--format", "kicadxml", "-o", str(output),
                          str(schematic)], capture_output=True, text=True, errors="replace", timeout=timeout)
        if invocation.returncode or not output.is_file():
            raise ValueError(f"KiCad could not load {schematic.name}: {invocation.stderr or invocation.stdout}")
        return ET.parse(output)


def _native(schematic, cli, timeout):
    tree = _xml(schematic, cli, timeout)
    parts = [(x.get("ref"), x.findtext("value", "")) for x in tree.findall("components/comp")]
    if len(dict(parts)) != len(parts):
        raise ValueError("Native netlist contains duplicate physical references")
    nets = {x.get("name"): sorted((n.get("ref"), n.get("pin")) for n in x.findall("node"))
            for x in tree.findall("nets/net")}
    return dict(parts), nets, tree.findtext("design/tool"), len(tree.findall("design/sheet"))


def _publish(files, destination):
    """Publish new files only. Roll back this call's links if another output wins a race."""
    published = []
    try:
        for file in files:
            target = destination / file.name
            os.link(file, target)
            published.append(target)
    except Exception:
        for p in published:
            p.unlink()
        raise


def import_schematic(source, target, *, cli=None, timeout=180, sheets=(), project=None):
    source, target = Path(source).resolve(strict=True), Path(target).resolve()
    if target.suffix.lower() != ".kicad_sch" or target.exists():
        raise ValueError("Schematic target must be a new .kicad_sch path")
    paths = [source, *sheets] if sheets else discover_sheets(source)
    root, loaded = _graph(paths)
    if loaded[root].path != source:
        raise ValueError(f"Supplied schematic is a child. Use the root {loaded[root].path.name}")
    project = Path(project).resolve(strict=True) if project else None
    d = design.build_design(list(loaded.values()), target.stem, None, project)
    if d.issues:
        raise ValueError(f"Unsupported or incomplete Altium sheet hierarchy: {d.issues}")
    library_declarations, variant_names = [], []
    if project:
        from altium_project import _manifest
        lines, _, _ = _manifest(project)
        variant_names = [values.get("description", name) for name, values in variants._sections("".join(lines)).items()
                         if re.fullmatch(r"ProjectVariant\d+", name, re.I)]
        for decl in _project_settings(project).get("DOCUMENTPATH", []):
            if Path(decl).suffix.lower() in (".lib", ".schlib", ".intlib", ".pcblib"):
                library_declarations.append(decl)
            if Path(decl).suffix.lower() == ".schdoc" and _name(decl) not in loaded:
                raise ValueError(f"Project-declared schematic missing: {decl}")
    placed_libraries = sorted({p.rec.text("SOURCELIBRARYNAME") for sheet in loaded.values()
                               for p in sheet.parts if p.rec.text("SOURCELIBRARYNAME") not in ("", "*")})
    model_types = Counter()
    for sheet in loaded.values():
        _, rows, _ = records.read_schdoc_records(sheet.path)
        model_types.update(r.text("MODELTYPE") for r in rows if r.type == model.IMPLEMENTATION)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".schdoc-") as temp:
        tmp = Path(temp)
        refs = design.instance_references(d, {})
        written = writer.write_sheets(d, tmp, refs, {}, 20250114)
        files = [Path(p) for p in written["files"]]
        libs = _libraries(files, tmp)
        parts, nets, version, sheet_count = _native(tmp / target.name, cli, timeout)
        expected = {refs.get((node.kicad_path, p.uid), p.designator)
                    for node in d.nodes() for p in node.sheet.parts if p.designator and not p.designator.startswith("#")}
        if set(parts) != expected:
            raise ValueError(f"Native component references differ after import: {sorted(expected ^ set(parts))}")
        if sheet_count != len(list(d.root.walk())):
            raise ValueError("KiCad netlist lost sheet instances in conversion")
        _publish(sorted(tmp.iterdir()), target.parent)
    return dict(source=str(source), target=str(target), schematic=str(target), source_sha256=_sha(source),
                backend=f"lucatib/kicad-mcp@{READER_COMMIT} schematic modules + KiCad 9 format",
                source_sheets=[{"path": str(s.path), "sha256": _sha(s.path), "placed_units": len(s.parts)}
                               for s in loaded.values()],
                native_sheets=[str(target.parent / f.name) for f in files], symbol_libraries=libs,
                project_libraries_declared=library_declarations, placed_symbol_source_libraries=placed_libraries,
                variants_not_projected=variant_names,
                source_model_counts=dict(model_types), unmapped_model_types={k:n for k,n in model_types.items() if k!="PCBLIB"},
                footprints="Altium model names retained as Altium_Footprint fields; footprint mapping is separate.",
                schematic_version=20250114, verifier=version, components=len(parts), nets=len(nets),
                pin_nodes=sum(map(len, nets.values())), sheet_instances=sheet_count,
                issues=written["issues"], approximations=written["approximations"], not_converted=written["not_converted"])


def _passive_edits(baseline, selected):
    """Allow different serialization or formatting, then only root placed R/C/L Value edits."""
    originals, updates = {}, {}
    docs = [sx.parse(path.read_text(encoding="utf-8-sig")) for path in (baseline, selected)]
    for doc, values in zip(docs, (originals, updates)):
        for instance in sx.children(doc, "symbol"):
            fields = {p[1]: p for p in sx.children(instance, "property")}
            if "Reference" not in fields or "Value" not in fields:
                continue
            ref = fields["Reference"][2]
            if not re.fullmatch(r"[RCL][0-9]+", ref):
                continue
            if ref in values:
                raise ValueError(f"Ambiguous repeated passive designator {ref}")
            values[ref] = fields["Value"][2]
            fields["Value"][2] = "*boardlab-passive-value*"
    if docs[0] != docs[1] or originals.keys() != updates.keys():
        raise ValueError("Native SchDoc output supports only root-sheet passive Value changes")
    edits = {ref: (originals[ref], val) for ref, val in updates.items() if val != originals[ref]}
    for ref, (before, after) in edits.items():
        if not PASSIVE_VALUE.fullmatch(before) or not PASSIVE_VALUE.fullmatch(after):
            raise ValueError(f"{ref}: a passive value edit must preserve any additional engineering specifications")
    return edits


def _replace_text(raw, before, after):
    head, nul, tail = raw.partition(b"\x00")
    tokens = head.split(b"|")
    found = Counter()
    for i, field in enumerate(tokens):
        key, sep, val = field.partition(b"=")
        kind = key.upper()
        if not sep or kind not in (b"TEXT", b"%UTF8%TEXT"):
            continue
        found[kind] += 1
        encoding = "utf-8" if kind.startswith(b"%") else "latin-1"
        if val.decode(encoding) != before:
            raise ValueError("Conflicting Altium text representation in passive parameter")
        try:
            encoded = after.encode(encoding)
        except UnicodeEncodeError as exc:
            raise ValueError("New passive value cannot be represented by the existing Altium text encoding") from exc
        tokens[i] = key + sep + encoded
    if not found or any(v != 1 for v in found.values()):
        raise ValueError("Missing or repeated Altium TEXT property")
    return b"|".join(tokens) + nul + tail


def _record_updates(sheet, edits):
    matches = {}
    for ref, (before, after) in edits.items():
        parts = [p for p in sheet.parts if p.designator == ref]
        if len(parts) != 1 or parts[0].value != before:
            raise ValueError(f"{ref}: source component/value differs from the imported baseline")
        part = parts[0]
        param = part.param("Comment")
        if param is not None and param.text.startswith("="):
            param = part.param(param.text[1:])
        if param is None or param.text != before or param.rec.type != model.PARAMETER:
            raise ValueError(f"{ref}: unsupported or missing source value parameter")
        if param.rec.bool("ISREADONLY") or part.rec.bool("LOCKED"):
            raise ValueError(f"{ref}: the source marks this passive or its value as locked")
        matches[param.rec.index] = (before, after, ref, param.name)
    return matches


def _write_document(source, dest, changes):
    if not changes:
        shutil.copyfile(source, dest)
        return {"changed_streams": [], "byte_identical": True}
    with source.open("rb") as reader:
        binary = reader.read(8) == CFB_MAGIC
    if binary:
        from altium_cfb import rewrite_streams
        with open_ole(source) as ole:
            stream = ole.openstream("FileHeader").read()
        rebuilt = bytearray()
        for i, (kind, body) in enumerate(_framed(stream), -1):
            if i in changes:
                if kind:
                    raise ValueError("Source value record is binary and cannot be edited")
                body = _replace_text(body, *changes[i][:2])
            rebuilt.extend(len(body).to_bytes(3, "little") + bytes((kind,)) + body)
        return rewrite_streams(source, dest, {("FileHeader",): rebuilt})
    lines = source.read_bytes().splitlines(keepends=True)
    i = -1
    for pos, line in enumerate(lines):
        if line.strip():
            if i in changes:
                body = line.rstrip(b"\r\n")
                lines[pos] = _replace_text(body, *changes[i][:2]) + line[len(body):]
            i += 1
    dest.write_bytes(b"".join(lines))
    return {"format": "Altium ASCII SchDoc", "edited_record_count": len(changes)}


def _check_children(baseline, selected):
    """Compare every referenced child file too, even if the optimizer changed no root values."""
    stack = [(baseline, selected)]
    visited = set()
    while stack:
        old, new = stack.pop()
        if old in visited:
            continue
        visited.add(old)
        doc = sx.parse(old.read_text(encoding="utf-8-sig"))
        for symbol in sx.children(doc, "sheet"):
            paths = [p[2] for p in sx.children(symbol, "property") if p[1].lower() == "sheetfile"]
            if len(paths) != 1:
                raise ValueError("Unsupported native child sheet reference")
            old_child, new_child = [(p.parent / paths[0]).resolve() for p in (old, new)]
            if not old_child.is_relative_to(baseline.parent) or not new_child.is_relative_to(selected.parent):
                raise ValueError("Child sheet is outside the private native project")
            if _sha(old_child) != _sha(new_child):
                raise ValueError("Altium writeback of edited child sheets requires separate source ownership")
            stack.append((old_child, new_child))


def write_schematic(source, baseline, selected, target, *, cli=None, timeout=180):
    """Publish a checked copy. Source, baseline, selected and new target must be file paths."""
    source, baseline, selected = [Path(p).resolve(strict=True) for p in (source, baseline, selected)]
    target = Path(target).resolve()
    if source.suffix.lower() != ".schdoc" or target.suffix.lower() != ".schdoc" or target.exists():
        raise ValueError("SchDoc writeback requires a saved source and a fresh .SchDoc destination")
    if any(p.suffix.lower() != ".kicad_sch" for p in (baseline, selected)):
        raise ValueError("SchDoc writeback requires native baseline and selected .kicad_sch files")
    edits = _passive_edits(baseline, selected)
    _check_children(baseline, selected)
    inputs = discover_sheets(source)
    if len(inputs) > 1 and edits:
        raise ValueError("Passive writeback currently requires a single-sheet Altium design")
    changes = _record_updates(_load(source), edits)
    source_hash = _sha(source)
    base_parts, base_nets, _, _ = _native(baseline, cli, timeout)
    final_parts, final_nets, _, _ = _native(selected, cli, timeout)
    if base_nets != final_nets:
        raise ValueError("Selected native schematic has an unexpected electrical connectivity change")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".schdoc-write-") as temp:
        tmp = Path(temp)
        input_dir = tmp / "input"
        input_dir.mkdir()
        # Preserve the original basename and paths throughout validation, even when a user renames the output.
        pending = input_dir / source.name
        storage = _write_document(source, pending, changes)
        for child in inputs:
            if child != source:
                child_copy = input_dir / child.relative_to(source.parent)
                child_copy.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(child, child_copy)
        verification = tmp / "native" / baseline.name
        result = import_schematic(pending, verification, cli=cli, timeout=timeout)
        reread_values, reread_nets, version, _ = _native(verification, cli, timeout)
        if reread_values != final_parts or reread_nets != final_nets:
            raise ValueError("Re-imported SchDoc component values or native pin connectivity differ from selected design")
        if _sha(source) != source_hash:
            raise ValueError("Source schematic changed during writeback")
        os.link(pending, target)
    return dict(source=str(source), target=str(target), source_sha256=source_hash, output_sha256=_sha(target),
                changes=[dict(ref=ref, old=old, new=new, altium_parameter=param, record_index=i)
                         for i, (old, new, ref, param) in changes.items()],
                storage=storage, verification="independent native KiCad XML netlists match in pin membership and values",
                verifier=version, matched_components=len(base_parts), matched_nets=len(base_nets),
                unchanged_child_sheets=[str(p) for p in inputs if p != source], reimport_issues=result["not_converted"])
