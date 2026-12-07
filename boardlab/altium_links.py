"""Compare Altium project imports by actual KiCad pin/pad memberships, independently of net naming."""
from collections import defaultdict
import json
from pathlib import Path
import sys
import tempfile

from altium_pcb import kicad_python
from altium_schematic import _xml
import worker_process


def _board_pads(path):
    worker_process.prepare_kicad_worker()
    import pcbnew
    board = pcbnew.LoadBoard(str(path))
    entries = []
    for footprint in board.GetFootprints():
        identifier = footprint.GetFPID()
        model = str(identifier.GetLibItemName())
        nickname = str(identifier.GetLibNickname())
        entries.append({"ref": footprint.GetReference(), "id": f"{nickname}:{model}" if nickname else model,
                        "model": model,
                        "pads": [[pad.GetNumber(), pad.GetNetname()] for pad in footprint.Pads() if pad.GetNumber()]})
    return entries


def _describe_pins(pins):
    return [[ref, number] for ref, number in sorted(pins)]


def _compare_sets(schematic, pcb):
    """Pin memberships include logical singletons and use complete, unambiguous terminal identifiers."""
    schematic = {name: pins for name, pins in schematic.items() if pins}
    pcb = {name: pins for name, pins in pcb.items() if pins}
    pcb_by_pins = {frozenset(pins): name for name, pins in pcb.items()}
    same_name, aliases, footprint_nets = [], [], set()
    unmatched = {}
    for name, pins in sorted(schematic.items()):
        match = pcb_by_pins.get(frozenset(pins))
        if match is None:
            unmatched[name] = pins
        else:
            footprint_nets.add(match)
            if name == match:
                same_name.append(name)
            else:
                aliases.append(dict(schematic=name, pcb=match, pins=_describe_pins(pins)))
    other = {name: pins for name, pins in pcb.items() if name not in footprint_nets}
    by_pin = {pin: name for name, pins in other.items() for pin in pins}
    reverse = defaultdict(set)
    splits, partial, one_side = [], [], []
    for name, pins in sorted(unmatched.items()):
        peers = sorted({by_pin[p] for p in pins if p in by_pin})
        for peer in peers:
            reverse[peer].add(name)
        if len(peers) > 1:
            splits.append(dict(schematic=name, pcb_nets=peers, pins=_describe_pins(pins)))
        elif peers:
            mirror = other[peers[0]]
            partial.append(dict(schematic=name, pcb=peers[0], schematic_only_pins=_describe_pins(pins-mirror),
                                pcb_only_pads=_describe_pins(mirror-pins)))
        else:
            one_side.append(dict(name=name, pins=_describe_pins(pins)))
    merges = [dict(pcb=name, schematic_nets=sorted(peers), pads=_describe_pins(other[name]))
              for name, peers in sorted(reverse.items()) if len(peers)>1]
    board_only = [dict(name=name, pads=_describe_pins(pins)) for name,pins in sorted(other.items()) if name not in reverse]
    return dict(identical_names_and_membership=same_name, exact_membership_aliases=aliases,
                schematic_split_across_pcb_nets=splits, pcb_merges_schematic_nets=merges,
                partial_overlap=partial, nets_only_schematic=one_side, nets_only_pcb=board_only,
                schematic_groups=len(schematic), pcb_groups=len(pcb))


def compare_project(sch, board, cli=None):
    """Return a diagnostic from independent native readers. Never changes the design or net names."""
    sch, board = Path(sch).resolve(strict=True), Path(board).resolve(strict=True)
    tree = _xml(sch, cli, 180)
    with tempfile.TemporaryDirectory() as temp:
        output = Path(temp) / "pads.json"
        p = worker_process.run([kicad_python(), str(Path(__file__).resolve()), "--pads", str(board), str(output)],
                               capture_output=True, text=True, errors="replace", timeout=180)
        if p.returncode or not output.is_file():
            raise RuntimeError(worker_process.failure_message(p.returncode, p.stdout + p.stderr))
        board_rows = json.loads(output.read_text(encoding="utf-8"))
    schematic_parts = {comp.get("ref"): comp.findtext("fields/field[@name='Altium_Footprint']", default="")
                       for comp in tree.findall("components/comp")}
    board_parts = defaultdict(list)
    for row in board_rows:
        board_parts[row["ref"]].append(row)
    duplicates = sorted(r for r, values in board_parts.items() if len(values) > 1)
    sch_refs, pcb_refs = set(schematic_parts), set(board_parts)
    shared = (sch_refs & pcb_refs) - set(duplicates)
    sch_nets = {x.get("name"): {(p.get("ref"), p.get("pin")) for p in x.findall("node")} for x in tree.findall("nets/net")}
    pad_names = defaultdict(set)
    for ref, rows in board_parts.items():
        if ref in duplicates:
            continue
        for number, net in rows[0]["pads"]:
            pad_names[ref, number].add(net)
    pcb_nets = defaultdict(set)
    multi, empty = [], []
    for pin, names in sorted(pad_names.items()):
        if len(names)>1:
            multi.append(dict(pin=list(pin), assignments=sorted(names)))
        elif names == {""}:
            empty.append(list(pin))
        else:
            pcb_nets[next(iter(names))].add(pin)
    exact, different, undefined = [], [], []
    for ref in sorted(shared):
        s, b = schematic_parts[ref], board_parts[ref][0]
        pair = dict(ref=ref, schematic_model=s, pcb_item=b["model"], pcb_id=b["id"])
        if s and s == b["model"]:
            exact.append(pair)
        elif s:
            different.append(pair)
        else:
            undefined.append(pair)
    empty_set = {tuple(pin) for pin in empty}
    nc_matches = [dict(schematic=name, pin=list(next(iter(pins)))) for name,pins in sorted(sch_nets.items())
                  if name.startswith("unconnected-(") and len(pins)==1 and pins.issubset(empty_set)]
    def restrict(nets):
        return {key: {pin for pin in pins if pin[0] in shared} for key,pins in nets.items()}
    return dict(scope="Assigned pin/pad net membership; copper continuity, ERC, KiCad UUID linkage and DRC are separate checks.",
                only_in_schematic=sorted(sch_refs-pcb_refs), only_in_pcb=sorted(pcb_refs-sch_refs),
                shared_reference_count=len(shared), duplicated_pcb_references=duplicates, ambiguous_pad_assignments=multi,
                unassigned_pcb_pads=empty, schematic_unconnected_singletons_on_unassigned_pads=nc_matches,
                footprint_exact_matches=exact, footprint_differences=different,
                footprint_unspecified=undefined, complete_pin_sets=_compare_sets(sch_nets,pcb_nets),
                shared_reference_pin_sets=_compare_sets(restrict(sch_nets),restrict(pcb_nets)))


if __name__ == "__main__" and len(sys.argv) == 4 and sys.argv[1] == "--pads":
    Path(sys.argv[3]).write_text(json.dumps(_board_pads(Path(sys.argv[2]))), encoding="utf-8")
