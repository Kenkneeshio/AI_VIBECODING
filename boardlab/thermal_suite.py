"""Routed-board DC ampacity from KiPI's copper FEM and layered board heat solver."""
import argparse
import json
import math
import os
from pathlib import Path
import subprocess
import worker_process
import sys
import tempfile


def _num(cfg, key, default=None, minimum=0.0, inclusive=False):
    value = float(cfg[key] if key in cfg else default)
    if not math.isfinite(value) or value < minimum or (value == minimum and not inclusive):
        raise ValueError(f"Invalid {key}: {value}")
    return value


def _stackup(snap, specified):
    from kipi.core.model.stackup import build_stackup
    from kipi.dc.thermal.materials import lookup

    if specified is None:
        if not snap.stackup.from_board:
            raise ValueError("Board has no full stackup. Specify copper_um, dielectric and board_thickness_mm.")
        origin = "KiCad stackup"
    else:
        cu = snap.stackup.copper
        if len(cu) != 2:
            raise ValueError("The simple stackup override is for two layers. Supply the multilayer stackup on the board.")
        if set(specified) != {"copper_um", "board_thickness_mm", "dielectric"}:
            raise ValueError("Specify copper_um, board_thickness_mm and dielectric in the stackup override.")
        thick = _num(specified, "copper_um") / 1000
        gap = _num(specified, "board_thickness_mm") - 2 * thick
        material = specified["dielectric"]
        if gap <= 0 or not isinstance(material, str) or lookup(material).assumed:
            raise ValueError("Use a recognized laminate and board thickness greater than both copper foils.")
        entries = [("cu", cu[0].id, thick, "", 0), ("diel", -1, gap, material, 0),
                   ("cu", cu[1].id, thick, "", 0)]
        snap.stackup = build_stackup(entries, [c.id for c in cu], {c.id: c.name for c in cu},
                                     coatings=snap.stackup.coatings)
        origin = "explicit two-layer override"
    if not snap.stackup.dielectrics or any(c.thickness_mm <= 0 for c in snap.stackup.copper):
        raise ValueError("Missing layer thicknesses in thermal stackup")
    return origin


def _plot_temperature(model, temps, snap, point, path):
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    peak = point["peak_at"]
    layer = next(i for i, lid in enumerate(model.layers) if snap.stackup.layer(lid).name == peak["layer"])
    fig = Figure(figsize=(7, 4.5), constrained_layout=True)
    FigureCanvasAgg(fig)
    ax = fig.add_subplot()
    half = model.d / 2
    extent = [model.x[0]-half, model.x[-1]+half, model.y[-1]+half, model.y[0]-half]
    raster = ax.imshow(temps[layer], extent=extent, origin="upper", interpolation="nearest", cmap="inferno")
    ax.plot(peak["x_mm"], peak["y_mm"], "x", color="#24ddf2", label=f'Peak {point["peak_c"]:.2f} °C')
    ax.set(xlabel="Board x (mm)", ylabel="Board y (mm)",
           title=f'{peak["layer"]} temperature at {point["current_a"]:g} A')
    ax.legend(loc="upper right")
    fig.colorbar(raster, ax=ax, label="Temperature (°C)", shrink=0.8)
    fig.savefig(path, dpi=135)


def _frame(board, cfg, out):
    import numpy as np
    from kipi.dc.pi.model import PISetup
    from kipi.dc.pi.tree import solve_tree
    from kipi.dc.thermal.model import BoardThermalModel, ThermalSettings, board_geometry
    from kipi.dc.thermal.cosim import heat_sources
    from kipi.sources.kicad_pcb.reader import read_board

    recognized = {"net","source_pad","load_pad","current_a","ambient_c","max_rise_c","grid_mm",
                  "airflow_m_s","capacity_ceiling_a","stackup","source","python","tolerance_c","max_iterations",
                  "max_nodes","capacity_rel_tol","electrical_edge_mm","via_plating_um"}
    unknown = set(cfg) - recognized
    if unknown:
        raise ValueError(f"Unknown thermal options: {sorted(unknown)}")
    current = _num(cfg, "current_a")
    target = _num(cfg, "max_rise_c")
    cap = _num(cfg, "capacity_ceiling_a", current * 16)
    ambient = _num(cfg, "ambient_c", minimum=-273.15)
    flow = _num(cfg, "airflow_m_s", minimum=0, inclusive=True)
    grid = _num(cfg, "grid_mm")
    max_nodes = int(_num(cfg, "max_nodes", 160000))
    tol = _num(cfg, "tolerance_c", min(0.02, target / 500))
    if tol >= target / 4:
        raise ValueError("Convergence tolerance must be below one quarter of the allowed rise.")
    max_iterations = int(_num(cfg, "max_iterations", 25))
    resolution = _num(cfg, "capacity_rel_tol", 0.01)
    if resolution > 0.2:
        raise ValueError("capacity_rel_tol must be at most 0.2")
    snap = read_board(str(board))
    origin = _stackup(snap, cfg.get("stackup"))
    if not snap.outline or any(z.net and not any(z.filled.values()) for z in snap.zones):
        raise ValueError("Provide a closed board outline and fill copper zones for a thermal analysis.")
    minx, miny, maxx, maxy = board_geometry(snap).bounds
    net = cfg["net"]
    tracks = [t for t in snap.tracks if t.net == net]
    if not tracks:
        raise ValueError(f"No routed track for {net!r}")
    width = min(t.width_mm for t in tracks)
    if not width > 0 or grid > width / 2 + 1e-10:
        raise ValueError(f"Use grid_mm <= {width / 2:g} for the {width:g} mm minimum track width.")

    def terminal(key):
        ref, number = cfg[key].rsplit(".", 1)
        matches = [p for p in snap.pads if p.net == net and p.footprint == ref and p.number == number]
        if len(matches) != 1:
            raise ValueError(f"Expected one {net} pad for {cfg[key]!r}, found {len(matches)}.")
        return {"ref": ref, "net": net, "pins": [number]}

    source, load = terminal("source_pad"), terminal("load_pad")
    if source == load:
        raise ValueError("Source and load must be distinct pads.")
    setup = PISetup.from_dict({"vrms": [{"name":"source","output":source,"voltage":1.0}],
                               "loads": [{"name":"load","supply":load,"current":current}]})
    setup.settings.max_edge_mm = _num(cfg, "electrical_edge_mm", min(0.5, width))
    if "via_plating_um" in cfg:
        plating = _num(cfg, "via_plating_um") / 1000
        for rule in setup.settings.via_rules:
            rule.plating_mm = plating
    meshes = {}
    settings = ThermalSettings(enabled=True, ambient_c=ambient, airflow_m_s=flow, grid_mm=grid,
                               component_heat=False)

    def build_model(pitch):
        from dataclasses import replace
        cells = math.ceil((maxx-minx)/pitch) * math.ceil((maxy-miny)/pitch) * len(snap.stackup.copper)
        if cells > max_nodes:
            raise ValueError(f"Thermal grid needs {cells} nodes, exceeding max_nodes={max_nodes}.")
        return BoardThermalModel(snap, replace(settings, grid_mm=pitch), via_rules=setup.settings.via_rules)

    def solve(model, amps):
        setup.loads[0].current = amps
        temps = np.where(model.inside, ambient, np.nan)[None].repeat(len(model.layers), axis=0)
        factors = {}
        for iteration in range(1, max_iterations + 1):
            tree = solve_tree(snap, setup, temperature=model.sampler(temps),
                              mesh_cache=meshes, factor_cache=factors)
            if len(tree.loads) != 1 or tree.loads[0].status or not math.isfinite(tree.loads[0].drop):
                raise ValueError("Load has no verified DC path to the source.")
            if len(tree.groups) != 1 or not all(g.converged for g in tree.groups.values()):
                raise ValueError("Electrical FEM did not converge.")
            group = next(iter(tree.groups.values())).result
            fields = group.fields
            summary = fields.summary
            if abs(summary["load_current_total"] - amps) > amps*1e-5 or summary["kcl_error"] > 1e-5:
                raise ValueError("Terminal current balance check failed.")
            xy, w, layers, by_kind = heat_sources(tree, snap, setup, settings)
            heat = model.empty_heat()
            model.deposit(heat, xy, w, layers)
            new = model.solve(heat)
            if not np.isfinite(new[:,model.inside]).all():
                raise ValueError("Nonfinite interior thermal solution.")
            delta = float(np.nanmax(np.abs(new - temps)))
            temps = new
            if delta <= tol:
                break
        else:
            raise ValueError(f"Thermal equilibrium not established at {amps:g} A in {max_iterations} iterations.")
        heat_w = float(sum(by_kind.values()))
        cooling_w = float(np.nansum((temps - ambient) * model.g_conv))
        if heat_w <= 0 or abs(cooling_w - heat_w) > max(heat_w * 1e-5, 1e-11):
            raise ValueError("Thermal generation/dissipation balance failed.")
        layer, iy, ix = np.unravel_index(np.nanargmax(temps),temps.shape)
        peak = float(temps[layer,iy,ix])
        tri = int(np.nanargmax(fields.j_density))
        center = group.mesh.points[group.mesh.tris[tri]].mean(axis=0)
        result = {"current_a":amps,"rise_c":peak-ambient,"peak_c":peak,"joule_w":heat_w,
                  "heat_rejected_w":cooling_w,"drop_v":float(tree.loads[0].drop),
                  "mean_face_rise_c":float(np.nanmean(temps[[0,-1]])-ambient),
                  "peak_at":{"x_mm":float(model.x[ix]),"y_mm":float(model.y[iy]),
                             "layer":snap.stackup.layer(model.layers[layer]).name},
                  "max_j_a_mm2":float(fields.j_density[tri]),
                  "max_j_at":{"x_mm":float(center[0]),"y_mm":float(center[1]),
                              "layer":snap.stackup.layer(int(group.mesh.tri_layer[tri])).name},
                  "copper_mesh_triangles":int(len(group.mesh.tris)),"heat_by_kind_w":by_kind,
                  "iterations":iteration,"last_change_c":delta}
        return result, temps

    model = build_model(grid)
    operating, temps = solve(model, current)
    out.mkdir(parents=True, exist_ok=True)
    map_file = out / "temperature-map.npz"
    np.savez_compressed(map_file,temperature_c=temps,x_mm=model.x,y_mm=model.y,
                        layers=[snap.stackup.layer(i).name for i in model.layers])
    heat_image = out / "hotspot.png"
    _plot_temperature(model, temps, snap, operating, heat_image)
    evaluated = {current: operating}
    def evaluate(amps):
        if amps not in evaluated:
            evaluated[amps], _ = solve(model, amps)
        return evaluated[amps]["rise_c"]
    # Start near the requested rise; use only actual solves to establish each endpoint.
    probe = min(cap,current * math.sqrt(target / max(operating["rise_c"], 1e-12)))
    lo, hi = 0., None
    for _ in range(60):
        rise = evaluate(probe)
        if rise > target:
            hi = probe
        else:
            lo = probe
        if hi is None:
            if probe >= cap:
                break
            probe = min(cap, max(probe * 1.25, 1e-10))
        else:
            if hi-lo <= resolution * hi:
                break
            probe = (lo + hi)/2
    else:
        raise ValueError("Could not bracket the capacity within the requested precision.")
    # A second grid assesses sensitivity to cell-center placement, not manufacturing uncertainty.
    coarse_model = build_model(1.5*grid)
    coarse, _ = solve(coarse_model, current)
    fine_pass = operating["rise_c"] <= target
    coarse_pass = coarse["rise_c"] <= target
    detail = (f'{current:g} A peak rise: fine grid {operating["rise_c"]:.6g} °C, '
              f'coarse grid {coarse["rise_c"]:.6g} °C (limit {target:g} °C).')
    if fine_pass != coarse_pass:
        detail += " Mesh-sensitive result: the grids disagree on the limit. Refine grid_mm and rerun."

    endpoints = []
    for label, amps in (("lower", lo), ("upper", hi)):
        if amps is None:
            continue
        fine_rise = evaluate(amps)
        endpoint = {"bound":label, "current_a":amps, "fine_rise_c":fine_rise}
        try:
            point = coarse if amps == current else solve(coarse_model, amps)[0]
            endpoint["coarse_rise_c"] = point["rise_c"]
            endpoint["same_limit_result"] = (fine_rise <= target) == (point["rise_c"] <= target)
        except ValueError as exc:
            endpoint["coarse_solve_error"] = str(exc)
        endpoints.append(endpoint)

    result = {"name":"thermal","status":"pass" if fine_pass and coarse_pass else "fail",
              "detail":detail, "operating_mesh_agreement":fine_pass == coarse_pass,
              "net":net,"source_pad":cfg["source_pad"],"load_pad":cfg["load_pad"],
              "operating":operating,"max_rise_c":target,"min_routed_width_mm":width,
              "capacity_lower_a":lo,"capacity_upper_a":hi,"capacity_ceiling_a":cap,
              "capacity_kind":"bracket" if hi is not None else "at least the tested ceiling",
              "capacity_grid_mm":grid, "capacity_grid_basis":"fine grid only",
              "capacity_endpoint_mesh_comparison":endpoints,
              "sweep":[{"a":a,"rise_c":r["rise_c"]} for a,r in sorted(evaluated.items())],
              "thermal_map":str(map_file),"thermal_image":str(heat_image),"ambient_c":ambient,"airflow_m_s":flow,
              "heat_transfer_w_m2k_per_face":settings.h_w_mm2_k()*1e6,
              "stackup_origin":origin,"board_thickness_mm":snap.stackup.board_thickness_mm,
              "copper_um":{c.name:c.thickness_mm*1000 for c in snap.stackup.copper},
              "dielectrics":[{"material":m,"thickness_mm":t,"k_xy_w_mk":d.k_w_mk,
                              "k_z_w_mk":d.k_through,"assumed_material":d.assumed} for m,t,d in model.dielectrics],
              "grid_mm":grid,"coarser_grid_mm":1.5*grid,"coarser_grid_rise_c":coarse["rise_c"],
              "grid_sensitivity_c":abs(coarse["rise_c"]-operating["rise_c"]),
              "rho_ohm_m_at_20c":setup.settings.rho_ohm_mm/1000,"tcr_per_c":setup.settings.tcr_per_c,
              "barrel_plating_um":[{"kind":v.kind,"um":v.plating_mm*1000} for v in setup.settings.via_rules],
              "engine":"KiPI DC electrical FEM and layered board thermal conductance matrix",
              "model_scope":"Stationary two-terminal constant DC load. Real copper of all nets spreads heat; "
                            "only the selected net generates Joule heat. Both faces cool to the same ambient. "
                            "Board edges are adiabatic. External return path, packages, connectors, enclosure, "
                            "nearby heat sources, pulses and fatigue are outside this calculation.",
              "uncertainty":"Grid sensitivity and the current bracket quantify numerical resolution only. "
                            "Copper thickness, laminate conductivity, airflow and boundary conditions require physical validation."}
    return result


def run_thermal(board, output, config, timeout=300):
    if config is None or config is False:
        return {"name":"thermal","status":"skipped","detail":"No thermal load or boundary conditions configured."}
    try:
        if not isinstance(config, dict):
            raise ValueError("Thermal configuration must be an object")
        here = Path(__file__).resolve().parent
        marker = here / "suite-root.txt"
        root = Path(marker.read_text(encoding="utf-8-sig").strip()) if marker.is_file() else here
        runtime = Path(os.environ.get("BOARDLAB_ELECTRICAL_RUNTIME", root / "tool-data/electrical-runtime"))
        ki = runtime.parent / "extra/KiPI"
        src = Path(config.get("source") or os.environ.get("BOARDLAB_KIPI_SOURCE") or ki / "source/KiPI-HEAD").resolve()
        exe = Path(config.get("python") or os.environ.get("BOARDLAB_KIPI_PYTHON") or ki / "env/Scripts/python.exe").resolve()
        if not exe.is_file() or not (src/"kipi/dc/thermal").is_dir():
            return {"name":"thermal","status":"skipped","detail":"KiPI thermal runtime missing. Set BOARDLAB_KIPI_SOURCE and BOARDLAB_KIPI_PYTHON."}
        output = Path(output).resolve()
        output.mkdir(parents=True, exist_ok=True)
        dest = Path(tempfile.mkdtemp(dir=output, prefix="thermal-"))
        req = {"board":str(Path(board).resolve(strict=True)), "config":config, "source":str(src),"output":str(dest)}
        proc = worker_process.run([str(exe),str(Path(__file__).resolve()),"--worker"],input=json.dumps(req),
                              text=True,encoding="utf-8",errors="replace",capture_output=True,timeout=timeout,
                              env={**os.environ,"PYTHONUTF8":"1","OPENBLAS_NUM_THREADS":"1","OMP_NUM_THREADS":"1"})
        (dest/"worker.log").write_text(proc.stdout + proc.stderr,encoding="utf-8")
        if proc.returncode:
            raise RuntimeError(f'Thermal worker: {proc.stderr.strip()[-900:]}')
        return json.loads((dest/"thermal.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, subprocess.SubprocessError, RuntimeError) as exc:
        return {"name":"thermal","status":"error","detail":str(exc)}


if __name__ == "__main__":
    worker_process.isolate_windows_worker()
    if sys.argv[1:] == ["--worker"]:
        req = json.load(sys.stdin)
        sys.path.insert(0, req["source"])
        out = Path(req["output"])
        res = _frame(req["board"], req["config"], out)
        (out/"thermal.json").write_text(json.dumps(res,indent=2,allow_nan=False),encoding="utf-8")
    else:
        p = argparse.ArgumentParser(description=__doc__)
        p.add_argument("board")
        p.add_argument("--config",required=True)
        p.add_argument("--out",required=True)
        a = p.parse_args()
        res = run_thermal(a.board,a.out,json.loads(Path(a.config).read_text(encoding="utf-8-sig")))
        print(json.dumps(res,indent=2))
        sys.exit(0 if res["status"]=="pass" else 2)

