"""Create a single-sheet KiCad 9 project from a component, pin-net, and placement recipe."""
import argparse
from functools import lru_cache
import json
import math
import os
from pathlib import Path
import re
import worker_process
import sys
import tempfile
import uuid
import xml.etree.ElementTree as ET

if __name__ == "__main__":
    worker_process.prepare_kicad_worker()

import pcbnew as pcb


def quote(text):
    return json.dumps(str(text), ensure_ascii=False)


def token_value(atom):
    return json.loads(atom) if atom.startswith('"') else atom


def items(tree, key):
    return [n for n in tree if isinstance(n, list) and n[0] == key]


def sexpr(tree):
    if isinstance(tree, str):
        return tree
    return "("+" ".join(sexpr(n) for n in tree)+")"


TOKEN = re.compile(r'"(?:\\.|[^"\\])*"|[()]|[^\s()"]+')


@lru_cache(maxsize=12)
def read_lib(path):
    return path.read_text(encoding="utf-8-sig")


def library_symbol(root, symbol_id):
    lib, name = split_id(symbol_id)
    data = read_lib(root / "symbols" / (lib+".kicad_sym"))
    match = re.search(r"\(symbol\s+"+re.escape(quote(name))+r"(?=\s|\))", data)
    if not match:
        raise ValueError(f"No {symbol_id} in installed KiCad library")
    stack = [[]]
    for token in TOKEN.finditer(data, match.start()):
        v = token.group()
        if v == "(":
            node = []
            stack[-1].append(node)
            stack.append(node)
        elif v == ")":
            stack.pop()
            if len(stack)==1:
                break
        else:
            stack[-1].append(v)
    tree = stack[0][0]
    if len(stack) != 1:
        raise ValueError(f"Invalid symbol definition {symbol_id}")
    if items(tree,"extends"):
        raise ValueError(f"{symbol_id} is a derived library symbol. Use an explicit single-unit symbol definition.")
    tree[1] = quote(symbol_id)
    pins = {}
    for unit in items(tree, "symbol"):
        _, unit_no, style = token_value(unit[1]).rsplit("_",2)
        if int(unit_no) > 1:
            raise ValueError(f"{symbol_id} is a multi-unit symbol; this recipe supports single-unit symbols")
        if style not in ("0","1"):
            continue
        for pin in items(unit,"pin"):
            pin_id = token_value(items(pin,"number")[0][1])
            if pin_id in pins:
                raise ValueError(f"{symbol_id} has duplicate pin {pin_id}")
            pins[pin_id] = tuple(float(n) for n in items(pin,"at")[0][1:])
    if not pins:
        raise ValueError(f"No pins in {symbol_id}")
    return sexpr(tree), pins


def split_id(value):
    if not isinstance(value, str) or value.count(":") != 1:
        raise ValueError(f"Expected a KiCad library ID, got {value!r}")
    names = value.split(":")
    if any(not v or v in (".","..") or any(c in v for c in '/\\\x00') for v in names):
        raise ValueError(f"Invalid KiCad library ID {value}")
    return names


def pair(values):
    if (not isinstance(values,(tuple,list)) or len(values)!=2 or
        not all(type(v) in (int,float) and math.isfinite(v) for v in values)):
        raise ValueError(f"Expected two finite numbers, got {values!r}")
    return values


def fmt(x, y):
    return f"{x:.6f} {y:.6f}"


def vector(x,y):
    return pcb.VECTOR2I(pcb.FromMM(x),pcb.FromMM(y))


def check_keys(obj, keys):
    unknown = set(obj)-set(keys)
    if unknown:
        raise ValueError(f"Unknown recipe fields: {sorted(unknown)}")


def generate(recipe, dest, libroot, cli, frames=None):
    check_keys(recipe, ["name","title","board_mm","components","spice_directives","copper_layers",
                        "clearance_mm","track_width_mm"])
    name = recipe["name"]
    if not isinstance(name,str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}",name):
        raise ValueError("name must be a short ASCII project basename")
    def uid(key):
        return str(uuid.uuid5(uuid.NAMESPACE_URL,f"urn:kicad:boardlab:{name}:{key}"))
    stem = dest/name
    def out(suffix):
        return stem.with_suffix(suffix)
    width, height = pair(recipe["board_mm"])
    if min(width,height)<=0:
        raise ValueError("board_mm dimensions must be positive")
    parts = recipe["components"]
    if not isinstance(parts,list) or not parts:
        raise ValueError("components must be a nonempty list")
    refs, libs, pcb_parts = set(), {}, {}
    sch = []
    font = "(font (size 1 1))"
    root_id = uid("root")
    frame_number = 0

    def schematic_text():
        header = (f'(kicad_sch (version 20250114) (generator "eeschema") (generator_version "9.0") '
                  f'(uuid "{root_id}") (paper "A3") (title_block (title {quote(recipe.get("title",name))})) (lib_symbols')
        return "\n".join([header,*(d[0] for d in libs.values()),")",*sch,
                         '(sheet_instances (path "/" (page "1")))','(embedded_fonts no)',')'])+"\n"

    def frame(board=None):
        nonlocal frame_number
        if frames is None:
            return
        frame_number += 1
        ext = ".kicad_sch" if board is None else ".kicad_pcb"
        target = frames/f"{frame_number:06d}{ext}"
        with tempfile.TemporaryDirectory(dir=frames) as tmp:
            staged = Path(tmp)/target.name
            if board is None:
                staged.write_text(schematic_text(),encoding="utf-8")
            elif not pcb.SaveBoard(str(staged),board):
                raise ValueError("Could not write PCB milestone")
            os.replace(staged,target)
    for index, part in enumerate(parts):
        check_keys(part,["ref","symbol","value","footprint","pins","pcb_mm","schematic_mm","rotation",
                         "exclude_from_sim","fields"])
        ref,symbol,value,footprint = (part[k] for k in ("ref","symbol","value","footprint"))
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*[0-9]", ref) or ref.upper() in refs:
            raise ValueError(f"Invalid or duplicate reference: {ref}")
        refs.add(ref.upper())
        if symbol not in libs:
            libs[symbol] = library_symbol(libroot,symbol)
        _, pins = libs[symbol]
        mapping = part["pins"]
        if not isinstance(mapping,dict) or set(mapping)!=set(pins):
            raise ValueError(f"{ref}: pins must specify every pin number; expected {sorted(pins)}. Use null for NC.")
        if any(v is not None and (not isinstance(v,str) or not v.strip()) for v in mapping.values()):
            raise ValueError(f"Invalid net name for {ref}")
        x,y = pair(part.get("schematic_mm",[50.8+63.5*(index%5),50.8+48.26*(index//5)]))
        if any(abs(round(v/1.27)-v/1.27)>1e-5 for v in (x,y)):
            raise ValueError(f"{ref}: place schematic anchors on the 1.27 mm grid")
        px,py = pair(part["pcb_mm"])
        if not (0<=px<=width and 0<=py<=height):
            raise ValueError(f"{ref}: pcb_mm anchor is outside the outline")
        rotation = part.get("rotation",0)
        if type(rotation) not in (int,float) or not math.isfinite(rotation):
            raise ValueError(f"Invalid rotation for {ref}")
        pcb_parts[ref] = (part, px, py, rotation)
        properties = {"Reference":ref, "Value":value, "Footprint":footprint}
        extras = part.get("fields",{})
        if set(properties) & set(extras):
            raise ValueError(f"{ref}: reserved property name in fields")
        properties.update(extras)
        fields = []
        for k,v in properties.items():
            visible = k in ("Reference","Value")
            dx = 6.35 if visible else 0
            dy = {"Reference":-1.27,"Value":1.27}.get(k,0)
            fields.append(f'(property {quote(k)} {quote(v)} (at {fmt(x+dx,y+dy)} 0) '
                          f'(effects {font} {"(hide yes)" if not visible else ""}))')
        instance_pins = [f'(pin {quote(n)} (uuid "{uid(ref+":pin:"+n)}"))' for n in pins]
        exclude = part.get("exclude_from_sim", False)
        if type(exclude) is not bool:
            raise ValueError(f"{ref}: exclude_from_sim must be boolean")
        sch.append(f'(symbol (lib_id {quote(symbol)}) (at {fmt(x,y)} 0) (unit 1) '
                   f'(exclude_from_sim {"yes" if exclude else "no"}) (in_bom yes) (on_board yes) (dnp no) '
                   f'(uuid "{uid(ref)}") {" ".join(fields + instance_pins)} '
                   f'(instances (project {quote(name)} (path "/{root_id}" (reference {quote(ref)}) (unit 1)))))')
        for pin,(offset_x,offset_y,angle) in pins.items():
            anchor = (x+offset_x,y-offset_y)
            net = mapping[pin]
            if net is None:
                sch.append(f'(no_connect (at {fmt(*anchor)}) (uuid "{uid(ref+":nc:"+pin)}"))')
                continue
            rad = math.radians(angle)
            endpoint = (anchor[0]-5.08*math.cos(rad),anchor[1]+5.08*math.sin(rad))
            sch.append(f'(wire (pts (xy {fmt(*anchor)}) (xy {fmt(*endpoint)})) (stroke (width 0) '
                       f'(type default)) (uuid "{uid(ref+":wire:"+pin)}"))')
            label_angle = int(180+angle)%360
            align = "right" if label_angle in (180,270) else "left"
            sch.append(f'(global_label {quote(net)} (shape bidirectional) (at {fmt(*endpoint)} {label_angle}) '
                       f'(effects {font} (justify {align})) (uuid "{uid(ref+":label:"+pin)}"))')
        frame()
    directives = recipe.get("spice_directives",[])
    if not isinstance(directives,list) or not all(isinstance(v,str) for v in directives):
        raise ValueError("spice_directives must be a list of lines")
    if directives:
        sch.append(f'(text {quote(chr(10).join(directives))} (exclude_from_sim no) (at 25.4 20.32 0) '
                   f'(effects {font} (justify left top)) (uuid "{uid("spice")}"))')
        frame()
    out(".kicad_sch").write_text(schematic_text(),encoding="utf-8")
    clearance, track_width = pair([recipe.get("clearance_mm",0.2),recipe.get("track_width_mm",0.25)])
    if min(clearance,track_width)<=0:
        raise ValueError("clearance_mm and track_width_mm must be positive")
    project = {"meta":{"filename":name+".kicad_pro","version":1},"sheets":[[root_id,"Root"]],
               "net_settings":{"meta":{"version":3},"classes":[{"name":"Default","clearance":clearance,
                                "track_width":track_width,"via_diameter":0.8,"via_drill":0.4}]}}
    out(".kicad_pro").write_text(json.dumps(project, indent=2)+"\n",encoding="utf-8")
    xml = dest/"netlist.xml"
    cmd = worker_process.run([str(cli),"sch","export","netlist","--format","kicadxml","-o",str(xml),
                          str(out(".kicad_sch"))],capture_output=True,text=True,errors="replace")
    if cmd.returncode:
        raise ValueError("KiCad rejected the generated schematic: "+cmd.stderr+cmd.stdout)
    netlist = ET.parse(xml)
    xml.unlink()
    board = pcb.BOARD()
    layers = recipe.get("copper_layers",2)
    if type(layers) is not int or layers not in range(2,33,2):
        raise ValueError("copper_layers must be even, from 2 to 32")
    board.SetCopperLayerCount(layers)
    corners = [(100,80),(100+width,80),(100+width,80+height),(100,80+height)]
    for a,b in zip(corners,corners[1:]+corners[:1]):
        edge = pcb.PCB_SHAPE(board)
        edge.SetShape(pcb.SHAPE_T_SEGMENT)
        edge.SetStart(vector(*a))
        edge.SetEnd(vector(*b))
        edge.SetLayer(pcb.Edge_Cuts)
        edge.SetWidth(pcb.FromMM(0.05))
        board.Add(edge)
    frame(board)
    node_info = {}
    for net in netlist.findall("./nets/net"):
        info = pcb.NETINFO_ITEM(board,net.attrib["name"])
        board.Add(info)
        for node in net.findall("node"):
            node_info[node.get("ref"),node.get("pin")] = (info,node.attrib)
    for ref,(part,px,py,rotation) in pcb_parts.items():
        lib, fpname = split_id(part["footprint"])
        fp = pcb.FootprintLoad(str(libroot/"footprints"/(lib+".pretty")), fpname)
        if not fp:
            raise ValueError(f"Footprint unavailable: {part['footprint']}")
        fp.SetFPIDAsString(part["footprint"])
        fp.SetReference(ref)
        fp.SetValue(part["value"])
        fp.SetPath(pcb.KIID_PATH("/"+uid(ref)))
        fp.SetSheetfile(name+".kicad_sch")
        fp.SetSheetname("")
        fp.SetPosition(vector(100+px,80+py))
        fp.SetOrientationDegrees(rotation)
        fp.Reference().SetTextAngle(pcb.EDA_ANGLE(0,pcb.DEGREES_T))
        pad_numbers = set()
        for pad in fp.Pads():
            pin = pad.GetNumber()
            if not pin:
                continue
            pad_numbers.add(pin)
            if pin not in part["pins"]:
                raise ValueError(f"{ref}: footprint electrical pad {pin} missing from symbol")
            node = node_info.get((ref,pin))
            if node:
                info, attrs = node
                expected = part["pins"][pin]
                if expected is not None and info.GetNetname()!=expected:
                    raise ValueError(f"{ref}.{pin}: expected {expected}, exported as {info.GetNetname()}")
                pad.SetNet(info)
                pad.SetPinType(attrs.get("pintype",""))
                pad.SetPinFunction(attrs.get("pinfunction",""))
            elif part["pins"][pin] is not None:
                raise ValueError(f"{ref}.{pin} is missing from the schematic netlist")
        if set(part["pins"])-pad_numbers:
            raise ValueError(f"{ref}: missing footprint pads {sorted(set(part['pins'])-pad_numbers)}")
        board.Add(fp)
        frame(board)
    if not pcb.SaveBoard(str(out(".kicad_pcb")),board):
        raise ValueError("Failed to save generated PCB")
    # KiCad's headless exporter sometimes saves user-local view state.
    out(".kicad_prl").unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recipe",type=Path)
    parser.add_argument("output",type=Path,help="new project directory")
    parser.add_argument("--library-root",type=Path,help="KiCad data directory containing symbols and footprints")
    parser.add_argument("--kicad-cli",type=Path)
    parser.add_argument("--frames",type=Path,help="separate directory for atomic schematic and placement milestones")
    args = parser.parse_args()
    dest = args.output.resolve()
    if dest.exists():
        raise ValueError(f"Output directory already exists: {dest}")
    bindir=Path(sys.executable).parent
    libroot=args.library_root or bindir.parent/"share/kicad"
    cli=args.kicad_cli or bindir/("kicad-cli.exe" if os.name=="nt" else "kicad-cli")
    if not cli.is_file() or not (libroot/"symbols").is_dir():
        raise ValueError("Specify the installed --library-root and --kicad-cli")
    recipe = json.loads(args.recipe.read_text("utf-8-sig"))
    if args.frames:
        args.frames = args.frames.resolve()
        if args.frames == dest or dest in args.frames.parents:
            raise ValueError("Frames must be outside the new project")
        args.frames.mkdir(parents=True,exist_ok=True)
        if any(args.frames.glob("*.kicad_*")):
            raise ValueError("Frames directory already contains KiCad files")
    dest.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        staged = Path(tmp)/"project"
        staged.mkdir()
        generate(recipe,staged,libroot,cli,args.frames)
        staged.rename(dest)
    print(dest/(recipe["name"]+".kicad_pcb"))


if __name__=="__main__":
    try:
        main()
    except (ValueError,KeyError,TypeError,OSError,RuntimeError) as error:
        sys.exit(str(error))
