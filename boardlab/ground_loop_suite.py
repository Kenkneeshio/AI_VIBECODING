"""Solve explicitly modeled board/chassis/cable return loops with ngspice."""
from collections import deque
import cmath
import hashlib
import json
import math
from pathlib import Path
import shutil
import subprocess
import worker_process
import tempfile


def _number(value, label, minimum=None):
    if isinstance(value, bool):
        raise ValueError(f"{label} must be a number")
    value = float(value)
    if not math.isfinite(value) or (minimum is not None and value < minimum):
        raise ValueError(f"Invalid {label}")
    return value


def _text(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Provide {label}")
    return value.strip()


def _keys(mapping, allowed, label):
    if not isinstance(mapping, dict):
        raise ValueError(f"{label} must be an object")
    unknown = mapping.keys() - allowed
    if unknown:
        raise ValueError(f"Unknown {label} options: {sorted(unknown)}")


def _path(adjacent, start, end):
    parents = {start: None}
    queue = deque([start])
    while queue:
        node = queue.popleft()
        if node == end:
            steps = []
            while parents[node] is not None:
                previous, index, sign = parents[node]
                steps.append((index, sign))
                node = previous
            return list(reversed(steps))
        for neighbor, index, sign in adjacent[node]:
            if neighbor not in parents:
                parents[neighbor] = (node, index, sign)
                queue.append(neighbor)
    return None


def _add_edge(graph, a, b, index):
    graph[a].append((b, index, 1))
    graph[b].append((a, index, -1))


def _open_nets(board, board_file):
    """Use KiCad's unconnected-items DRC; other rule violations do not imply a copper break."""
    import pcbnew as k
    if board.GetConnectivity().GetUnconnectedCount(False) == 0:
        return set()
    cli = next((p/"kicad-cli.exe" for p in Path(k.__file__).resolve().parents
                if (p/"kicad-cli.exe").is_file()), None) or shutil.which("kicad-cli")
    if not cli:
        raise ValueError("KiCad CLI is required to distinguish open nets on this board")
    with tempfile.TemporaryDirectory() as folder:
        drc = Path(folder)/"drc.json"
        worker_process.run([str(cli), "pcb", "drc", "--format", "json", "-o", str(drc), str(board_file)],
                       capture_output=True, check=True, timeout=120)
        report = json.loads(drc.read_text(encoding="utf-8"))
    objects = {o.m_Uuid.AsString():o.GetNetname() for o in (*board.GetTracks(), *board.Zones())}
    for f in board.GetFootprints():
        objects.update((p.m_Uuid.AsString(), p.GetNetname()) for p in f.Pads())
    opens = set()
    for finding in report["unconnected_items"]:
        ids = [item["uuid"] for item in finding["items"]]
        if not ids or any(uid not in objects for uid in ids):
            raise ValueError("Cannot associate a KiCad open connection with its net")
        opens.update(objects[uid] for uid in ids)
    return opens


def _topology(board_file, config):
    import pcbnew as k

    board = k.LoadBoard(str(board_file))
    board.BuildConnectivity()
    by_pad = {}
    for footprint in board.GetFootprints():
        for pad in footprint.Pads():
            key = footprint.GetReference() + "." + pad.GetNumber()
            by_pad.setdefault(key, []).append(pad)
    nodes = {}
    contacts = {}
    for item in config["nodes"]:
        _keys(item, {"id", "pad", "net", "external"}, "contact")
        node = _text(item["id"], "node id")
        if node in nodes:
            raise ValueError(f"Duplicate node {node}")
        if "external" in item:
            if "pad" in item or "net" in item:
                raise ValueError(f"Ambiguous external node {node}")
            nodes[node] = {"id":node, "external":_text(item["external"], "external contact description")}
            continue
        key = _text(item["pad"], "unique KiCad pad")
        pads = by_pad.get(key, [])
        if len(pads) != 1 or not pads[0].GetNetname() or pads[0].GetNetname() != item["net"]:
            raise ValueError(f"Expected one {item['net']} pad at {key}")
        pad = pads[0]
        if key in (c["pad"] for c in nodes.values() if "pad" in c):
            raise ValueError(f"Pad {key} represents more than one node")
        p = pad.GetPosition()
        nodes[node] = {"id":node, "pad":key, "net":pad.GetNetname(), "xy_mm":[k.ToMM(p.x), k.ToMM(p.y)]}
        contacts[node] = pad
    if len(contacts) < 2:
        raise ValueError("Declare at least two physical board contacts")
    tree = {n:[] for n in nodes}
    pcb_network = {n:[] for n in nodes}
    branches, cycles, ids = [], [], set()
    valid = {"board_return", "chassis", "shield", "cable", "bond", "net_tie", "component"}
    opens = _open_nets(board, board_file)
    for index, item in enumerate(config["branches"]):
        _keys(item, {"id", "from", "to", "kind", "resistance_ohm", "inductance_h", "drive_v_rms",
                     "phase_deg", "drive_v_dc", "component_ref"}, "branch")
        name = _text(item["id"], "branch id")
        a, b, kind = item["from"], item["to"], item["kind"]
        if name in ids or a not in nodes or b not in nodes or a == b or kind not in valid:
            raise ValueError(f"Invalid branch endpoints, identifier or kind for {name}")
        ids.add(name)
        if kind in {"board_return", "net_tie", "component"}:
            if a not in contacts or b not in contacts:
                raise ValueError(f"{name} requires two KiCad contacts")
            pa, pb = contacts[a], contacts[b]
            if kind == "board_return":
                if pa.GetNetname() != pb.GetNetname() or pa.GetNetname() in opens:
                    raise ValueError(f"No verified continuous same-net board copper for {name}")
            elif kind == "net_tie":
                from ground_bond_scan import continuous_tie_group
                fp = pa.GetParentFootprint()
                if fp.GetReference() != pb.GetParentFootprint().GetReference() or not continuous_tie_group(board,fp,pa,pb):
                    raise ValueError(f"{name} lacks a continuous isolated copper bridge in one KiCad net-tie group")
            else:
                ref = _text(item["component_ref"], "component reference")
                if {pa.GetParentFootprint().GetReference(), pb.GetParentFootprint().GetReference()} != {ref}:
                    raise ValueError(f"Both pads of {name} must belong to component {ref}")
                if pa.GetParentFootprint().IsDNP():
                    raise ValueError(f"Component {ref} is marked DNP on this board")
            if kind == "board_return":
                if _path(pcb_network, a, b) is not None:
                    raise ValueError("The board_return branches duplicate a same-net copper mesh. "
                                     "Use one reduced board-return tree between contacts.")
                _add_edge(pcb_network, a, b, index)
        resistance = _number(item["resistance_ohm"], "resistance_ohm", 0)
        if resistance == 0:
            raise ValueError(f"Supply positive branch resistance for {name}")
        branch = {"id":name, "from":a, "to":b, "kind":kind, "resistance_ohm":resistance,
                  "inductance_h":_number(item["inductance_h"], "inductance_h", 0),
                  "drive_v_rms":_number(item.get("drive_v_rms", 0), "drive_v_rms", 0),
                  "phase_deg":_number(item.get("phase_deg", 0), "phase_deg"),
                  "drive_v_dc":_number(item.get("drive_v_dc", 0), "drive_v_dc")}
        branches.append(branch)
        if kind == "component":
            branch["component_ref"] = item["component_ref"]
        path = _path(tree, b, a)
        if path is None:
            _add_edge(tree, a, b, index)
        else:
            cycles.append([(index, 1)] + path)
    if not branches or any(not any(n in (e["from"], e["to"]) for e in branches) for n in nodes):
        raise ValueError("Connect every declared contact to at least one explicit branch")
    for a, pa in contacts.items():
        for b, pb in contacts.items():
            if a != b and pa.GetNetname() == pb.GetNetname():
                if pa.GetNetname() in opens:
                    raise ValueError(f"Resolve KiCad copper opens on {pa.GetNetname()} before modeling its contacts")
                if _path(pcb_network, a, b) is None:
                    raise ValueError(f"Declare a board_return for connected contacts {a} and {b}")
    # Each disconnected component needs one arbitrary simulator reference.
    spice_nodes = {}
    refs = []
    for n in nodes:
        if all(_path(tree, n, ref) is None for ref in refs):
            refs.append(n)
            spice_nodes[n] = "0"
        else:
            spice_nodes[n] = f"n{len(spice_nodes)}"
    probes = []
    seen = set()
    for probe in config.get("voltage_probes", []):
        _keys(probe, {"id", "positive", "negative", "max_diff_mv"}, "voltage probe")
        label = _text(probe["id"], "voltage probe ID")
        a, b = probe["positive"], probe["negative"]
        if label in seen or a == b or a not in nodes or b not in nodes:
            raise ValueError(f"Invalid or duplicate voltage probe {label}")
        path = _path(tree, a, b)
        if path is None:
            raise ValueError(f"Voltage probe {label} spans independent floating components")
        bound = _number(probe["max_diff_mv"], "max_diff_mv", 0) if "max_diff_mv" in probe else None
        probes.append((dict(id=label,positive=a,negative=b,max_diff_mv=bound), path))
        seen.add(label)
    return nodes, branches, cycles, spice_nodes, probes


def _currents(folder, exe, branches, spice_nodes, freqs, timeout):
    deck = ["BoardLab explicit return-loop fixture"]
    for i, branch in enumerate(branches):
        a, b = spice_nodes[branch["from"]], spice_nodes[branch["to"]]
        deck.append(f"V{i} {a} vs{i} DC {branch['drive_v_dc']:.17g} "
                    f"AC {branch['drive_v_rms']:.17g} {branch['phase_deg']:.17g}")
        after_r = f"vl{i}" if branch["inductance_h"] else b
        deck.append(f"R{i} vs{i} {after_r} {branch['resistance_ohm']:.17g}")
        if branch["inductance_h"]:
            deck.append(f"L{i} {after_r} {b} {branch['inductance_h']:.17g}")
    deck += [".control", "set noaskquit", "set wr_singlescale", "set numdgt=15"]
    for fi, hz in enumerate(freqs):
        deck.append(f"ac lin 1 {hz:.17g} {hz:.17g}" if hz else "op")
        vectors = " ".join(f"real(i(v{i})) imag(i(v{i}))" if hz else f"i(v{i})" for i in range(len(branches)))
        deck.append(f"wrdata f{fi}.dat {vectors}")
    deck += ["quit", ".endc", ".end"]
    (folder/"fixture.cir").write_text("\n".join(deck)+"\n", encoding="ascii")
    proc = worker_process.run([str(exe), "-b", "-o", "ngspice.log", "fixture.cir"], cwd=folder,
                          capture_output=True, timeout=timeout)
    if proc.returncode:
        raise ValueError(f"ngspice failed; inspect {folder/'ngspice.log'}")
    results = []
    for fi, hz in enumerate(freqs):
        path = folder/f"f{fi}.dat"
        if not path.is_file():
            raise ValueError(f"ngspice produced no result at {hz:g} Hz; inspect {folder/'ngspice.log'}")
        row = [float(v) for v in path.read_text().split()]
        ncols = 2 if hz else 1
        if (len(row) != 1 + ncols*len(branches) or not all(math.isfinite(v) for v in row)
                or (hz and not math.isclose(row[0], hz, rel_tol=1e-7))):
            raise ValueError(f"Invalid ngspice current vectors at {hz:g} Hz")
        results.append([complex(row[i], row[i+1] if hz else 0) for i in range(1, len(row), ncols)])
    return results


def run_ground_loop(board_path, output_dir, config, timeout=120):
    """Check circulating currents at specified frequencies (zero means DC)."""
    if config is False or config is None:
        return {"name":"ground_loop", "status":"skipped", "detail":"No return topology configured"}
    try:
        from emi_suite import electrical_runtime

        _keys(config, {"topology_source", "nodes", "branches", "frequencies_hz", "max_circulating_a_rms",
                       "voltage_probes", "executable"}, "ground-loop")
        source = _text(config["topology_source"], "topology and R/L/source provenance")
        limit = _number(config["max_circulating_a_rms"], "max_circulating_a_rms", 0)
        freqs = [_number(hz, "frequency", 0) for hz in config["frequencies_hz"]]
        if not freqs or len(freqs) != len(set(freqs)):
            raise ValueError("Supply distinct DC or AC frequencies")
        board_path = Path(board_path).resolve(strict=True)
        nodes, branches, cycles, spice_nodes, probes = _topology(board_path, config)
        exe = config.get("executable") or shutil.which("ngspice") or electrical_runtime()/"Qucs-S/bin/ngspice_con.exe"
        if not Path(exe).is_file():
            return {"name":"ground_loop", "status":"skipped", "detail":f"ngspice executable unavailable: {exe}"}
        output = Path(output_dir).resolve()
        output.mkdir(parents=True, exist_ok=True)
        folder = Path(tempfile.mkdtemp(prefix="ground-loop-", dir=output))
        data = _currents(folder, exe, branches, spice_nodes, freqs, timeout)
        metrics, worst = [], {"magnitude_a":0.0,"branch":None,"hz":None}
        voltage_failures = set()
        cycle_members = {i for cycle in cycles for i, _ in cycle}
        for hz, currents in zip(freqs, data):
            residual = {node:0j for node in nodes}
            edge_drops, branch_currents = [], []
            for i, (e, amps) in enumerate(zip(branches, currents)):
                residual[e["from"]] += amps
                residual[e["to"]] -= amps
                z = complex(e["resistance_ohm"], 2*math.pi*hz*e["inductance_h"])
                v = cmath.rect(e["drive_v_rms"], math.radians(e["phase_deg"])) if hz else e["drive_v_dc"]
                edge_drops.append(v+z*amps)
                mag = abs(amps)
                branch_currents.append(dict(branch=e["id"], real_a=amps.real, imag_a=amps.imag, magnitude_a=mag))
                if i in cycle_members and (worst["branch"] is None or mag > worst["magnitude_a"]):
                    worst = dict(magnitude_a=mag, branch=e["id"], hz=hz)
            kcl = max(map(abs, residual.values()))
            kvl = max((abs(sum(direction*edge_drops[i] for i,direction in cycle)) for cycle in cycles), default=0)
            if kcl > 1e-9+1e-7*max(map(abs,currents)) or kvl > 1e-9+1e-7*max(map(abs, edge_drops)):
                raise ValueError("Return-loop result failed branch current or loop voltage balance")
            voltages = []
            for probe, path in probes:
                mv = 1000 * sum(sign*edge_drops[i] for i,sign in path)
                bound = probe["max_diff_mv"]
                margin = None if bound is None else bound - abs(mv)
                if margin is not None and margin < 0:
                    voltage_failures.add(probe["id"])
                voltages.append(dict(id=probe["id"],real_mv=mv.real,imag_mv=mv.imag,magnitude_mv=abs(mv),margin_mv=margin))
            metrics.append(dict(hz=hz, branches=branch_currents, kcl_residual_a=kcl, kvl_residual_v=kvl,
                                voltage_probes=voltages, cycle_currents_a=[branch_currents[c[0][0]] for c in cycles]))
        detail = (f"{len(cycles)} independent return loop(s); peak circulating branch current "
                  f"{worst['magnitude_a']:.6g} A (limit {limit:g} A)." if cycles else
                  "No closed path among the declared return branches.")
        if voltage_failures:
            detail += " Voltage limit exceeded on " + ", ".join(sorted(voltage_failures)) + "."
        result = {"name":"ground_loop","status":"pass" if worst["magnitude_a"] <= limit and not voltage_failures else "fail",
                  "detail":detail,"topology_source":source,"nodes":list(nodes.values()),"branches":branches,
                  "board":str(board_path),"board_sha256":hashlib.sha256(board_path.read_bytes()).hexdigest(),
                  "solver":"ngspice DC operating point and AC small-signal R/L network","executable":str(exe),
                  "cycles":[[{"branch":branches[i]["id"],"direction":d} for i,d in c] for c in cycles],
                  "samples":metrics,"worst":worst,"max_circulating_a_rms":limit,"artifacts":str(folder),
                  "voltage_probes":[p for p,_ in probes], "voltage_limit_failures":sorted(voltage_failures),
                  "scope":"Linear lumped R/L branches at the supplied frequencies. AC phasor voltages/currents use RMS. "
                          "DC results use signed DC source voltage. Positive drive voltage is a drop from 'from' to 'to'. "
                          "Cycle currents refer to chords of the input-order spanning forest. The limit applies to the "
                          "magnitude on each physical cycle branch. Board copper meshes are represented by the declared "
                          "board-return impedances. Unspecified chassis contacts, parasitic coupling, mutual inductance, "
                          "distributed effects and load-return currents are outside the model."}
        (folder/"ground-loop.json").write_text(json.dumps(result,indent=2,allow_nan=False),encoding="utf-8")
        for filename, ylabel, group, name, factor, column in (
                ("ground-loop-curves.json", "Branch current magnitude (mA)", "branches", "branch", 1000, "magnitude_a"),
                ("ground-voltage-curves.json", "Differential voltage magnitude (mV)", "voltage_probes", "id", 1, "magnitude_mv")):
            series = [{"name":item[name], "x":freqs, "y":[factor*m[group][i][column] for m in metrics]}
                      for i,item in enumerate(metrics[0][group])]
            if series:
                (output/filename).write_text(json.dumps(dict(x_label="Frequency (Hz)", y_label=ylabel, series=series),
                                                       indent=2, allow_nan=False), encoding="utf-8")
        return result
    except ImportError as exc:
        return {"name":"ground_loop", "status":"skipped", "detail":f"KiCad Python dependency unavailable: {exc}"}
    except (OSError, KeyError, AttributeError, ValueError, TypeError, RuntimeError, subprocess.SubprocessError) as exc:
        return {"name":"ground_loop","status":"error","detail":str(exc)}


if __name__ == "__main__":
    worker_process.prepare_kicad_worker()
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("board")
    parser.add_argument("--config", required=True, help="A ground-loop configuration or BoardLab project profile")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    config = json.loads(Path(args.config).read_text(encoding="utf-8-sig"))
    if "analyses" in config:
        config = config["analyses"]["ground_loop"]
    result = run_ground_loop(args.board,args.out,config)
    print(json.dumps(result,indent=2))
    raise SystemExit(0 if result["status"] == "pass" else 2)
