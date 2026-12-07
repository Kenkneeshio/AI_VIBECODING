"""BoardLab analysis adapters. Workers isolate KiCad, ngspice and CUDA runtimes."""
import ctypes
import ctypes.util
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import worker_process
import sys
import time
from collections import defaultdict


def _save(path, value):
    Path(path).write_text(json.dumps(value, indent=2, allow_nan=False), encoding="utf-8")


def _number(value, label, minimum=0.0, zero=False):
    value = float(value)
    if not math.isfinite(value) or (value < minimum if zero else value <= minimum):
        raise ValueError(f"Invalid {label}: {value}")
    return value


def _result(name, status, detail, **extra):
    return dict(name=name, status=status, detail=detail, **extra)


def _kicad_cli(cfg):
    override = cfg.get("kicad_cli") or os.getenv("KICAD_CLI")
    if override:
        return Path(shutil.which(str(override)) or override).resolve()
    cli = shutil.which("kicad-cli")
    if cli:
        return Path(cli)
    root = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "KiCad"
    candidates = sorted(root.glob("*/bin/kicad-cli.exe"), key=lambda p: p.stat().st_mtime)
    return candidates[-1] if candidates else None


def _worker(kind, request, folder, exe, timeout, on_progress=None):
    dest = folder / (kind + "-worker.json")
    argv = [str(exe), str(Path(__file__).resolve()), kind, str(dest)]
    progress = folder / (kind + "-progress.jsonl")
    if on_progress:
        progress.write_text("", encoding="utf-8")
        request["progress"] = str(progress)
    with worker_process.popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, errors="replace", cwd=str(folder)) as proc:
        started = time.monotonic()
        payload = json.dumps(request)
        offset = 0
        try:
            while True:
                try:
                    stdout, stderr = proc.communicate(payload, timeout=0.4 if on_progress else timeout)
                    finished = True
                except subprocess.TimeoutExpired:
                    if time.monotonic() - started >= timeout:
                        raise
                    payload = None
                    finished = False
                if on_progress:
                    with progress.open("rb") as events:
                        events.seek(offset)
                        for line in events:
                            if not line.endswith(b"\n"):
                                break
                            on_progress(kind,json.loads(line))
                            offset = events.tell()
                if finished:
                    break
        except BaseException:
            proc.kill()
            proc.communicate()
            raise
    if proc.returncode or not dest.is_file():
        reason=worker_process.failure_message(proc.returncode,stderr or stdout)
        (folder/(kind+"-worker.log")).write_text(stderr or stdout or reason,encoding="utf-8")
        raise RuntimeError(f"{kind}: {reason}")
    return json.loads(dest.read_text(encoding="utf-8"))


def _event(request, text):
    if request.get("progress"):
        with open(request["progress"],"a",encoding="utf-8") as stream:
            stream.write(json.dumps(text)+"\n")


def _trace_dc(board, pcbnew, rail, tracks, zone_nets, copper_um):
    """Solve DC nodal voltages on a trace/via centerline resistor network."""
    import numpy as np

    net = rail["net"]
    if net in zone_nets:
        raise ValueError(f"{net}: poured copper requires a plane solver")
    edges = []
    xy_layers = defaultdict(set)
    vias = []
    for trace in tracks:
        kind=trace.GetClass()
        if kind=="PCB_VIA":
            vias.append(trace if isinstance(trace,pcbnew.PCB_VIA) else pcbnew.Cast_to_PCB_VIA(trace))
            continue
        if kind not in ("PCB_TRACK","PCB_ARC"):
            raise ValueError(f"{net}: unsupported routed item {kind}")
        layer = trace.GetLayer()
        a, b = [(p.x,p.y,layer) for p in (trace.GetStart(),trace.GetEnd())]
        if a == b:
            raise ValueError(f"{net}: unsupported closed or zero-length track")
        for x, y, layer in (a,b):
            xy_layers[x,y].add(layer)
        ohm = 0.01724 * pcbnew.ToMM(trace.GetLength()) / (copper_um * pcbnew.ToMM(trace.GetWidth()))
        edges.append((a,b,ohm))
    if not edges:
        raise ValueError(f"{net}: no routed trace segments")
    layer_z = {"F.Cu":0., "B.Cu":pcbnew.ToMM(board.GetDesignSettings().GetBoardThickness())}
    layer_z.update(rail.get("layer_z_mm", {}))
    if vias:
        plating = _number(rail["via_plating_um"], "via wall plating") * 0.001
    for via in vias:
        p = via.GetPosition()
        layers = sorted((float(layer_z[board.GetLayerName(k)]),k) for k in xy_layers[p.x,p.y]
                        if via.IsOnLayer(k))
        # Finished diameter and wall thickness imply the annular barrel area.
        area_mm2 = math.pi * plating * (pcbnew.ToMM(via.GetDrillValue()) + plating)
        for (z0,l0), (z1,l1) in zip(layers,layers[1:]):
            distance = _number(z1-z0, "via layer separation")
            edges.append(((p.x,p.y,l0),(p.x,p.y,l1), 1.724e-5 * distance / area_mm2))
    aliases = {}
    terminals = {}
    for fp in board.GetFootprints():
        for pad in fp.Pads():
            if pad.GetNetname() != net:
                continue
            pos = pad.GetPosition()
            anchors = [(pos.x,pos.y,k) for k in xy_layers[pos.x,pos.y] if pad.IsOnLayer(k)]
            if not anchors:
                raise ValueError(f"{net}: every pad requires a center-connected track")
            name = f"{fp.GetReference()}.{pad.GetNumber()}"
            if name in terminals:
                raise ValueError(f"{net}: ambiguous pad {name}")
            if len(anchors) > 1 and pad.GetAttribute() != pcbnew.PAD_ATTRIB_PTH:
                raise ValueError(f"{net}: unsupported multilayer pad {name}")
            node = anchors[0]
            terminals[name] = node
            for anchor in anchors:
                if anchor in aliases and aliases[anchor] != node:
                    raise ValueError(f"{net}: ambiguous coincident pad centers")
                aliases[anchor] = node
    source = rail["source_pad"]
    loads = {k:_number(v,"load current") for k,v in rail["loads_a"].items()}
    if not loads or source in loads:
        raise ValueError(f"{net}: provide distinct source and load pads")
    nodes = {terminals[source]:0}
    i, j, g = [], [], []
    connections = defaultdict(list)
    for a,b,ohm in edges:
        a, b = aliases.get(a,a), aliases.get(b,b)
        u, v = [nodes.setdefault(node,len(nodes)) for node in (a,b)]
        if u == v:
            continue
        i.append(u)
        j.append(v)
        g.append(1 / _number(ohm, "edge resistance"))
        connections[u].append(v)
        connections[v].append(u)
    reached, todo = set(), [0]
    while todo:
        here = todo.pop()
        if here not in reached:
            reached.add(here)
            todo.extend(connections[here])
    if len(reached) != len(nodes):
        raise ValueError(f"{net}: disconnected copper in centerline network")
    # Solve the grounded conductance matrix with Jacobi-preconditioned CG.
    n = len(nodes)
    i,j,g = np.asarray(i),np.asarray(j),np.asarray(g)
    if n < 2:
        raise ValueError(f"{net}: trace network needs at least two nodes")
    diag = np.bincount(i,g,n) + np.bincount(j,g,n)
    rhs = np.zeros(n)
    for name, amps in loads.items():
        rhs[nodes[terminals[name]]] += amps
    voltage = np.zeros(n)
    residual = rhs.copy()
    residual[0] = 0.
    direction = residual / diag
    norm = residual @ direction
    for _ in range(min(5*n+10,20000)):
        if np.max(np.abs(residual)) <= 1e-10 * max(np.max(rhs),1e-9):
            break
        flow = g * (direction[i] - direction[j])
        product = np.bincount(i,flow,n) - np.bincount(j,flow,n)
        product[0] = 0.
        alpha = norm / (direction @ product)
        voltage += alpha * direction
        residual -= alpha * product
        z = residual / diag
        next_norm = residual @ z
        direction = z + (next_norm / norm) * direction
        norm = next_norm
    else:
        raise ValueError(f"{net}: DC nodal solve did not converge")
    drops = {name:float(voltage[nodes[terminals[name]]]) for name in loads}
    loss = float(np.sum(g * (voltage[i]-voltage[j])**2))
    limit = _number(rail["max_drop_v"],"maximum rail drop",zero=True) if "max_drop_v" in rail else None
    return dict(net=net, source_pad=source, load_drop_v=drops, loads_a=loads, nodes=n,
                resistors=len(g), total_joule_w=loss, max_drop_v=limit,
                passed=limit is None or max(drops.values()) <= limit)


def _layout(req):
    import pcbnew

    board = pcbnew.LoadBoard(req["board"])
    cfg = req["config"]
    copper_um = _number(cfg.get("copper_um", 35), "copper thickness")
    traces = defaultdict(list)
    pads = defaultdict(list)
    for pad in board.GetPads():
        pads[pad.GetNetname()].append(pad)
    for track in board.GetTracks():
        if track.GetNetname():
            traces[track.GetNetname()].append(track)
    zone_nets = {zone.GetNetname() for zone in board.Zones() if not zone.GetIsRuleArea()}
    metrics = {}
    for net, tracks in sorted(traces.items()):
        edges = defaultdict(list)
        length = resistance = 0.
        widths = set()
        vias = arcs = 0
        for track in tracks:
            kind=track.GetClass()
            if kind=="PCB_VIA":
                vias += 1
                continue
            if kind not in ("PCB_TRACK","PCB_ARC"):
                raise ValueError(f"{net}: unsupported routed item {kind}")
            mm = pcbnew.ToMM(track.GetLength())
            width = pcbnew.ToMM(track.GetWidth())
            if width <= 0:
                raise ValueError(f"{net} contains zero-width copper")
            length += mm
            widths.add(width)
            resistance += 0.01724 * mm / (width * copper_um)
            arcs += kind=="PCB_ARC"
            a, b = [(p.x, p.y, track.GetLayer()) for p in (track.GetStart(), track.GetEnd())]
            edges[a].append(b)
            edges[b].append(a)
        ends = [a for a, neighbors in edges.items() if len(neighbors) == 1]
        chain = (not vias and net not in zone_nets and len(pads[net]) == len(ends) == 2
                 and all(len(v) <= 2 for v in edges.values()))
        if chain:
            seen = set()
            stack = [ends[0]]
            while stack:
                node = stack.pop()
                if node not in seen:
                    seen.add(node)
                    stack.extend(edges[node])
            # Require distinct terminal pads at the exact two ends of the path.
            def pad_ends(pad):
                point = pad.GetPosition()
                return {i for i, (x, y, layer) in enumerate(ends)
                        if (point.x, point.y) == (x, y) and pad.IsOnLayer(layer)}
            first, last = map(pad_ends, pads[net])
            chain = len(seen) == len(edges) and len(first) == len(last) == 1 and first != last
        metrics[net] = {"total_trace_mm": length, "widths_mm": sorted(widths), "via_count": vias,
                        "arc_count": arcs, "unbranched_two_pad": chain,
                        "series_trace_ohm_at_20c": resistance if chain else None}
    problems = []
    for section, key in (("max_length_mm", "total_trace_mm"), ("max_resistance_ohm", "series_trace_ohm_at_20c")):
        for net, limit in cfg.get(section, {}).items():
            limit = _number(limit, section, zero=True)
            val = metrics.get(net, {}).get(key)
            if val is None or val > limit:
                problems.append(f"{net} {key}={val}, maximum {limit}")
    for group in cfg.get("matched_groups", []):
        nets = group["nets"]
        if len(set(nets)) < 2 or len(set(nets)) != len(nets):
            raise ValueError("Each matched group requires distinct nets")
        if not all(metrics.get(net, {}).get("unbranched_two_pad") for net in nets):
            problems.append(f"Length matching requires a continuous, planar two-pad path on each of {nets}")
            continue
        lengths = [metrics[n]["total_trace_mm"] for n in nets]
        limit = _number(group["max_skew_mm"], "maximum skew", zero=True)
        if max(lengths) - min(lengths) > limit:
            problems.append(f"Length spread for {nets} exceeds {limit} mm")
    rails = []
    for rail in cfg.get("trace_dc", []):
        dc = _trace_dc(board, pcbnew, rail, traces.get(rail["net"], []), zone_nets, copper_um)
        rails.append(dc)
        if not dc["passed"]:
            problems.append(f"{dc['net']} exceeds {dc['max_drop_v']} V DC drop")
    return _result("layout", "fail" if problems else ("pass" if metrics else "skipped"), "; ".join(problems) or
                   f"Measured {len(metrics)} routed nets using nominal {copper_um:g} µm copper at 20 °C.",
                   nets=metrics, copper_um=copper_um, violations=problems, trace_dc=rails)


class _Complex(ctypes.Structure):
    _fields_ = [("real", ctypes.c_double), ("imag", ctypes.c_double)]


class _Vector(ctypes.Structure):
    _fields_ = [("name", ctypes.c_char_p), ("type", ctypes.c_int), ("flags", ctypes.c_short),
                ("real", ctypes.POINTER(ctypes.c_double)), ("complex", ctypes.POINTER(_Complex)),
                ("length", ctypes.c_int)]


def _sample_indices(count):
    return sorted({int(i * (count - 1) / 511) for i in range(512)}) if count > 512 else list(range(count))


def _spice(req):
    deck = Path(req["deck"])
    text = deck.read_text(encoding="utf-8-sig", errors="replace")
    analysis = req.get("analysis")
    if analysis and not re.fullmatch(r"(?:op|(?:ac|dc|tran) [A-Za-z0-9_+. /-]+)", analysis, re.I):
        raise ValueError("Use an op, ac, dc or tran analysis command")
    if re.search(r"^\s*\.control\b", text, flags=re.I | re.M):
        raise ValueError("The waveform adapter expects .op/.ac/.dc/.tran decks without .control scripts")
    if not analysis:
        cards = re.findall(r"^\s*\.(op|ac|dc|tran)\b([^\r\n]*)", text, re.I | re.M)
        if len(cards) > 1:
            raise ValueError("Set spice.analysis to select one of the deck's multiple analyses")
        if not cards and not re.search(r"^[VI]\S*\s+\S+\s+\S+\s", text, re.I | re.M):
            return _result("spice", "skipped", "Supply stimulus and an analysis directive or testbench.")
        analysis = " ".join(s.strip() for s in cards[0]).strip() if cards else "op"
    dll = req["library"]
    if os.name == "nt":
        dll_search = os.add_dll_directory(str(Path(dll).parent))
    lib = ctypes.CDLL(dll)
    logs = []
    cb_message = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_void_p)
    cb_exit = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_int, ctypes.c_bool, ctypes.c_bool,
                               ctypes.c_int, ctypes.c_void_p)

    @cb_message
    def message(data, ident, owner):
        logs.append(data.decode("utf-8", "replace"))
        return 0

    @cb_exit
    def exited(status, immediate, quit_requested, ident, owner):
        logs.append(f"controlled exit {status}")
        return 0

    next_event = 0.
    @cb_message
    def status(data, ident, owner):
        nonlocal next_event
        now = time.monotonic()
        if req.get("progress") and now >= next_event:
            _event(req, data.decode("utf-8", "replace"))
            next_event = now + 1.
        return 0

    lib.ngSpice_Init.argtypes = [ctypes.c_void_p] * 7
    lib.ngSpice_Command.argtypes = [ctypes.c_char_p]
    lib.ngSpice_Circ.argtypes = [ctypes.POINTER(ctypes.c_char_p)]
    lib.ngSpice_CurPlot.restype = ctypes.c_char_p
    lib.ngSpice_AllVecs.argtypes = [ctypes.c_char_p]
    lib.ngSpice_AllVecs.restype = ctypes.POINTER(ctypes.c_char_p)
    lib.ngGet_Vec_Info.argtypes = [ctypes.c_char_p]
    lib.ngGet_Vec_Info.restype = ctypes.POINTER(_Vector)
    if lib.ngSpice_Init(message, status, exited, None, None, None, None):
        raise RuntimeError("ngSpice_Init failed")
    # The bundled simulator ships its XSPICE code models outside the DLL folder.
    for cm in sorted((Path(dll).parent.parent / "lib" / "ngspice").glob("*.cm")):
        model_path = cm.as_posix()
        if os.name == "nt" and " " in model_path:
            short = ctypes.create_unicode_buffer(32768)
            if ctypes.windll.kernel32.GetShortPathNameW(model_path, short, len(short)):
                model_path = short.value
        lib.ngSpice_Command(f"codemodel {model_path}".encode())
    lib.ngSpice_Command(b"set ngbehavior=psa")
    lib.ngSpice_Command(b"set noaskquit")
    os.chdir(req["cwd"])
    lines = [s.encode() for s in text.splitlines()]
    circuit = (ctypes.c_char_p * (len(lines) + 1))(*lines, None)
    lib.ngSpice_Circ(circuit)
    lib.ngSpice_Command(analysis.encode())
    plot = lib.ngSpice_CurPlot()
    folder = Path(req["folder"])
    (folder / "spice.log").write_text("\n".join(logs), encoding="utf-8")
    errors = [line for line in logs if re.search(r"(?:\berror[: ]|\bfatal\b|simulation interrupted|"
                                                r"analysis aborted|controlled exit|doAnalyses:)", line, re.I)]
    if errors or not plot or not plot.lower().startswith(analysis.split()[0].lower().encode()):
        raise RuntimeError(f"ngspice did not finish {analysis}: " + " / ".join((errors or logs)[-6:]))
    names = lib.ngSpice_AllVecs(plot)
    voltage_names = set(req.get("vectors") or [])
    vectors = {}
    samples = {}
    index = 0
    while names and names[index]:
        raw = names[index]
        index += 1
        name = raw.decode("utf-8", "replace").lower()
        ptr = lib.ngGet_Vec_Info(raw)
        if not ptr or ptr.contents.length <= 0:
            continue
        vec = ptr.contents
        if vec.real:
            values = [vec.real[i] for i in range(vec.length)]
        elif vec.complex:
            values = [math.hypot(vec.complex[i].real, vec.complex[i].imag) for i in range(vec.length)]
        else:
            continue
        if not all(map(math.isfinite, values)):
            raise ValueError(f"Non-finite output in {name}")
        vectors[name] = {"min": min(values), "max": max(values), "points": len(values)}
        if name in {"frequency","time","v-sweep","i-sweep"} or not voltage_names or name in voltage_names:
            samples[name] = [values[i] for i in _sample_indices(len(values))]
    if not vectors:
        raise ValueError("Simulation returned no vectors")
    axis = next((n for n in ("frequency","time","v-sweep","i-sweep") if n in samples), None)
    axis_name = {"frequency":"Frequency (Hz)", "time":"Time (s)"}.get(axis, axis or "Sample")
    series = [{"name": n, "x": samples[axis] if axis else list(range(len(y))), "y": y}
              for n, y in samples.items() if n != axis]
    curves = folder / "spice-curves.json"
    _save(curves, {"x_label": axis_name, "y_label": "Magnitude (native units)" if axis == "frequency"
                   else "Native units", "series": series})
    problems = []
    for name, limit in req.get("limits", {}).items():
        vec = vectors.get(name.lower())
        if not limit or set(limit) - {"min","max"}:
            raise ValueError("Each SPICE limit requires min and/or max")
        if not all(math.isfinite(float(value)) for value in limit.values()):
            raise ValueError("Each SPICE limit must be finite")
        if (not vec or ("min" in limit and vec["min"] < float(limit["min"])) or
                ("max" in limit and vec["max"] > float(limit["max"]))):
            problems.append(f"{name}: observed {vec}, required {limit}")
    return _result("spice", "fail" if problems else "pass", "; ".join(problems) or
                   f"ngspice completed {analysis}, {max(v['points'] for v in vectors.values())} points.",
                   analysis=analysis, plot=plot.decode(), vectors=vectors, curves=str(curves),
                   source=req["source"], deck=str(deck), log=str(folder / "spice.log"))


def _pdn(req, on_progress=None):
    """Ideal AC source behind series R/L, parallel series-RLC capacitor branches."""
    model = req["model"]
    f0 = _number(model.get("start_hz", 100), "start frequency")
    f1 = _number(model.get("stop_hz", 1e8), "stop frequency", minimum=f0)
    points = int(model.get("points", 301))
    if not 2 <= points <= 1000000:
        raise ValueError("pdn.points must be 2..1000000")
    source_r = _number(model["source_r_ohm"], "source resistance")
    source_l = _number(model["source_l_h"], "source inductance", zero=True)
    capacitors = [(_number(c["c_f"], "C"), _number(c["esr_ohm"], "ESR"),
                   _number(c["esl_h"], "ESL", zero=True), _number(c.get("count", 1), "count"))
                  for c in model["capacitors"]]
    corners = [_number(c, "capacitance scale") for c in model.get("c_scales", [1])]
    if not corners or not capacitors:
        raise ValueError("pdn model requires capacitors and capacitance corners")
    backend = req["backend"]
    if backend == "cuda":
        import torch
        if not torch.cuda.is_available():
            raise RuntimeError("PyTorch cannot access CUDA in the selected Python")
        candidates = [i for i in range(torch.cuda.device_count()) if "3090" in torch.cuda.get_device_name(i)]
        device_index = candidates[0] if candidates else torch.cuda.current_device()
        frequency = torch.logspace(math.log10(f0), math.log10(f1), points,
                                   dtype=torch.float64, device=f"cuda:{device_index}")
        device = torch.cuda.get_device_name(device_index)
    else:
        frequency = [f0 * (f1 / f0)**(i / (points-1)) for i in range(points)]
        device = "CPU"
    series = []
    peaks = []
    target = _number(model["target_ohm"], "target impedance") if "target_ohm" in model else None
    sample = _sample_indices(points)
    for scale in corners:
        def impedance(hz):
            w = 2 * math.pi * hz
            admittance = 1 / (source_r + 1j*w*source_l)
            for c, r, l, count in capacitors:
                admittance = admittance + count / (r + 1j*(w*l - 1/(w*c*scale)))
            return abs(1 / admittance)
        if backend == "cuda":
            z = impedance(frequency)
            idx = int(z.argmax().item())
            peak, where = float(z[idx].item()), float(frequency[idx].item())
            xs, ys = frequency[sample].tolist(), z[sample].tolist()
        else:
            z = [impedance(f) for f in frequency]
            idx = max(range(points), key=z.__getitem__)
            peak, where = z[idx], frequency[idx]
            xs, ys = [frequency[i] for i in sample], [z[i] for i in sample]
        peaks.append({"c_scale": scale, "peak_ohm": peak, "at_hz": where})
        update = f"{len(peaks)}/{len(corners)} capacitor corners complete. Peak {peak:.6g} Ω at {where:.6g} Hz."
        if on_progress:
            on_progress("pdn",update)
        _event(req,update)
        series.append({"name":f"C × {scale:g}", "x":xs, "y":ys})
    if target is not None:
        series.append({"name":"Target", "x":[f0,f1], "y":[target,target]})
    curves = Path(req["folder"]) / "pdn-curves.json"
    _save(curves, {"x_label":"Frequency (Hz)", "y_label":"Impedance magnitude (Ω)", "series":series})
    violated = target is not None and any(p["peak_ohm"] > target for p in peaks)
    return _result("pdn", "fail" if violated else "pass",
                   f"Lumped PDN sweep on {device}, {points} frequencies × {len(corners)} corners." +
                   (" Target impedance exceeded." if violated else ""),
                   backend=backend, device=device, peaks=peaks, target_ohm=target, curves=str(curves))


def _ground_returns(board_path, folder, config, timeout):
    from ground_bond_scan import scan_board_bonds
    from ground_loop_suite import run_ground_loop

    cfg=dict(config)
    mode=cfg.pop("mode","simulate")
    nets=cfg.pop("reference_nets",None)
    if mode not in ("inventory","simulate"):
        raise ValueError("ground_loop.mode must be 'inventory' or 'simulate'")
    if nets is not None and (not isinstance(nets,list) or len(nets)<2 or
            not all(isinstance(net,str) and net for net in nets) or len(nets)!=len(set(nets))):
        raise ValueError("reference_nets must list at least two distinct ground net names")
    if mode=="inventory":
        if cfg or nets is None:
            raise ValueError("An inventory needs only mode and reference_nets. Use simulate for a driven fixture.")
        scan=scan_board_bonds(board_path,nets)
        count=scan["cycle_rank"]
        result=_result("ground_loop","fail" if count else "pass",
                       f"{len(scan['bonds'])} fitted inter-ground bond(s), {count} independent on-board cycle(s). "
                       +("Model the current in the detected cycles." if count else "Structural inventory completed."))
    else:
        result=run_ground_loop(board_path,folder,cfg,timeout)
        if "samples" not in result:
            return result
        contact={node["id"]:node for node in result["nodes"] if "pad" in node}
        nets=nets if nets is not None else sorted({node["net"] for node in contact.values()})
        if len(nets)<2:
            return result
        scan=scan_board_bonds(board_path,nets)
        incomplete=[]
        for bond in scan["bonds"]:
            # A fitted multi-pad tie can have several declared physical branches.
            links=[]
            for branch in result["branches"]:
                if branch["kind"] in ("component","net_tie"):
                    a,b=contact[branch["from"]],contact[branch["to"]]
                    if a["pad"] in bond["pads"] and b["pad"] in bond["pads"]:
                        links.append((a["net"],b["net"]))
            reached={bond["nets"][0]}
            for _ in bond["nets"]:
                for a,b in links:
                    if a in reached or b in reached: reached.update([a,b])
            if set(bond["nets"])-reached:
                incomplete.append(bond["id"])
        if incomplete:
            result["status"]="fail"
            result["detail"]+=" Fitted inter-ground bonds missing from the return model: "+", ".join(incomplete)+"."
        result["unmodeled_bonds"]=incomplete
    result["bond_scan"]=scan
    _save(folder/"ground-bonds.json",scan)
    if result.get("artifacts"):
        _save(Path(result["artifacts"])/"ground-loop.json",result)
    return result


def run_analyses(board_path, schematic_path, output_dir, config=None, on_progress=None, via_variant=None,stage="routing"):
    """Run independent checks and return machine-readable statuses and measurements."""
    cfg = dict(config or {})
    folder = Path(output_dir).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    cli = _kicad_cli(cfg)
    timeout = _number(cfg.get("timeout_s", 180), "analysis timeout")
    def layout():
        if not board_path:
            return _result("layout","skipped","No board provided.")
        python = cfg.get("kicad_python")
        if not python and cli and (cli.parent / "python.exe").exists():
            python = cli.parent / "python.exe"
        req = dict(board=str(Path(board_path).resolve()), config=cfg)
        return _worker("layout",req,folder,python or sys.executable,timeout,on_progress)
    def spice():
        opt = cfg.get("spice", {})
        if opt is False:
            return _result("spice","skipped","SPICE disabled by configuration.")
        lib = opt.get("library") or (str(cli.parent / "ngspice.dll") if cli and
              (cli.parent / "ngspice.dll").exists() else ctypes.util.find_library("ngspice"))
        if not lib:
            return _result("spice","skipped","ngspice shared library unavailable.")
        if opt.get("netlist"):
            deck = Path(opt["netlist"]).resolve()
            cwd = deck.parent
            source = "external netlist"
        else:
            if not cli or not schematic_path:
                return _result("spice","skipped","Schematic and kicad-cli or a SPICE netlist required.")
            sch = Path(schematic_path).resolve()
            cwd = sch.parent
            deck = folder / "schematic.cir"
            proc = worker_process.run([str(cli),"sch","export","netlist","--format","spice","-o",str(deck),
                                   str(sch)],capture_output=True,text=True, errors="replace",timeout=timeout)
            if proc.returncode or not deck.is_file():
                raise RuntimeError(f"SPICE export failed: {proc.stderr or proc.stdout}")
            if re.search(r"\b(error|failed)\b", proc.stderr, re.I):
                raise ValueError("KiCad SPICE export diagnostic: " + proc.stderr.strip())
            source = "KiCad schematic export"
        req = {**opt, "library":str(lib), "deck":str(deck), "source":source,"cwd":str(cwd),"folder":str(folder)}
        return _worker("spice",req,folder,sys.executable,timeout,on_progress)
    def pdn():
        model = cfg.get("pdn")
        if not model:
            return _result("pdn","skipped","No lumped rail model supplied.")
        gpu_python = model.get("gpu_python") or os.getenv("BOARDPILOT_GPU_PYTHON")
        backend = model.get("backend","auto")
        if backend not in {"cpu","cuda","auto"}:
            raise ValueError("pdn.backend must be auto, cpu or cuda")
        if backend == "auto":
            backend = "cuda" if gpu_python and int(model.get("points",301))*len(model.get("c_scales",[1])) >= 65536 else "cpu"
        req = dict(model=model,folder=str(folder),backend=backend)
        return (_worker("pdn",req,folder,gpu_python or sys.executable,timeout,on_progress)
                if backend == "cuda" else _pdn(req,on_progress))
    results = []
    checks = [("layout",layout),("spice",spice),("pdn",pdn)]
    if cfg.get("kipi_dc") is not None:
        from field_suite import run_kipi
        checks.append(("kipi_dc",lambda: run_kipi(board_path,folder,cfg["kipi_dc"],timeout)))
    if cfg.get("xyce") is not None and cfg["xyce"] is not False:
        from field_suite import run_xyce
        checks.append(("xyce",lambda: run_xyce(schematic_path,folder,cfg["xyce"],cli,timeout)))
    if cfg.get("gerber2ems"):
        from em_suite import run_gerber2ems
        checks.append(("gerber2ems",lambda: run_gerber2ems(board_path,folder,cfg["gerber2ems"],cli,on_progress)))
    if cfg.get("thermal"):
        from thermal_suite import run_thermal
        checks.append(("thermal",lambda: run_thermal(board_path,folder,cfg["thermal"],timeout)))
    if cfg.get("emi"):
        from emi_suite import run_emi
        checks.append(("emi",lambda: run_emi(board_path,schematic_path,folder,cfg["emi"],cli,on_progress)))
    if cfg.get("immunity"):
        from immunity_suite import run_immunity
        checks.append(("immunity",lambda: run_immunity(board_path,schematic_path,folder,cfg["immunity"],cli,timeout,on_progress)))
    if cfg.get("ground_noise"):
        from ground_noise_suite import run_ground_noise
        checks.append(("ground_noise",lambda: run_ground_noise(board_path,folder,cfg["ground_noise"],on_progress=on_progress)))
    if cfg.get("ground_loop"):
        def ground_loop():
            options=cfg["ground_loop"]
            evidence=[]
            if any("resistance_from_ground_noise" in branch for branch in options.get("branches",[])):
                from ground_noise_suite import resolve_return_resistances
                measurement=next((a for a in results if a["name"]=="ground_noise"),None)
                if measurement is None:raise ValueError("Ground return extraction requires analyses.ground_noise")
                options,evidence=resolve_return_resistances(options,measurement,board_path)
            checked=_ground_returns(board_path,folder,options,timeout)
            if evidence:checked["extracted_return_resistances"]=evidence
            return checked
        checks.append(("ground_loop",ground_loop))
    if cfg.get("crosstalk"):
        from crosstalk_suite import analyze_crosstalk
        checks.append(("crosstalk",lambda: analyze_crosstalk(board_path,folder,cfg["crosstalk"],on_progress=on_progress)))
    if cfg.get("via_design"):
        from via_suite import check_via_design
        checks.append(("via_design",lambda: check_via_design(board_path,folder,cfg["via_design"],variant=via_variant,stage=stage)))
    if cfg.get("dfm"):
        from dfm_suite import run_dfm
        checks.append(("dfm",lambda: run_dfm(board_path,folder,cfg["dfm"],timeout)))
    if cfg.get("dft"):
        from dft_suite import run_dft
        checks.append(("dft",lambda: run_dft(board_path,folder,cfg["dft"],timeout)))
    for name, check in checks:
        if on_progress:
            on_progress(name,"Starting analysis")
        try:
            results.append(check())
        except Exception as exc:
            results.append(_result(name,"error",str(exc)))
        if on_progress:
            on_progress(name,f"{results[-1]['status']}: {results[-1]['detail']}")
    _save(folder / "analyses.json",results)
    return results


if __name__ == "__main__":
    action, dest = sys.argv[1:]
    if action=="layout": worker_process.prepare_kicad_worker()
    else: worker_process.isolate_windows_worker()
    args = json.load(sys.stdin)
    _save(dest, {"layout":_layout,"spice":_spice,"pdn":_pdn}[action](args))
