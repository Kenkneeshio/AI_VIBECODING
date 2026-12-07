"""BoardLab CLI. Run with KiCad's bundled Python."""
import argparse
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import worker_process
import sys
import time
import traceback
import webbrowser

from timeline import Timeline
import optimizer_suite as search


def save(path, value):
    path.write_text(json.dumps(value, indent=2, default=str, allow_nan=False), encoding="utf-8")


def interference_report(rows, analysis):
    if "bond_scan" in analysis:
        scan=analysis["bond_scan"]
        rows.extend(["","### Fitted inter-ground bonds","",
                     f"The board contains {len(scan['bonds'])} supported bond(s) and {scan['cycle_rank']} "
                     "independent on-board cycle(s) among the selected ground nets.",""])
        for bond in scan["bonds"]:
            rows.append(f"- {bond['ref']} connects "+", ".join(bond["nets"])+" through "+", ".join(bond["pads"])+".")
    if analysis["name"]=="ground_loop" and "cycles" in analysis:
        rows.extend(["","### Ground loops and bonded references","",analysis["topology_source"],""])
        for index,cycle in enumerate(analysis["cycles"],1):
            rows.append(f"- Loop {index} uses "+", ".join(branch["branch"] for branch in cycle)+".")
        worst=analysis["worst"]
        if worst["branch"] is not None:
            rows.extend(["",f"Peak circulating current is {worst['magnitude_a']*1000:.3f} mA on "
                         f"{worst['branch']} at {worst['hz']:g} Hz. The limit is "
                         f"{analysis['max_circulating_a_rms']*1000:g} mA."])
        probes=analysis.get("voltage_probes",[])
        if probes:
            rows.extend(["","| Differential probe | Frequency (Hz) | Voltage magnitude (mV) | Margin (mV) |",
                         "|---|---:|---:|---:|"])
            for sample in analysis["samples"]:
                for probe in sample["voltage_probes"]:
                    margin=probe.get("margin_mv")
                    shown="—" if margin is None else f"{margin:.4f}"
                    rows.append(f"| {probe['id']} | {sample['hz']:g} | {probe['magnitude_mv']:.4f} | {shown} |")
        rows.extend(["",analysis["scope"]])
    if analysis["name"]=="ground_noise" and "dc" in analysis:
        dc=analysis["dc"]
        mesh=dc["meshes"][-1]
        source,sink,positive,negative=dc["pads"]
        rows.extend(["","### Voltage differences on the ground copper","",
                     f"{dc['current_a']:g} A from {source} to {sink} produces {mesh['shift_mv']:.6f} mV "
                     f"between {positive} and {negative}. The extracted transfer resistance is "
                     f"{mesh['transfer_ohm']*1000:.6f} mΩ. The driving-point resistance is "
                     f"{mesh['driving_point_ohm']*1000:.6f} mΩ.","",analysis["bounce"]["model_source"],"",
                     "| Frequency (MHz) | Load current (A RMS) | Noise (mV RMS) | Limit (mV RMS) |",
                     "|---:|---:|---:|---:|"])
        for tone in analysis["bounce"]["lines"]:
            rows.append(f"| {tone['hz']/1e6:g} | {tone['current_rms_a']:g} | {tone['noise_mv_rms']:.4f} | {tone['limit_mv']:g} |")
    if analysis["name"]=="crosstalk" and "checks" in analysis:
        bench=analysis["bench"]
        victim=analysis["victim"]
        near=analysis["ports"][analysis["aggressor"]]["near"]["anchor"]
        rows.extend(["","### Near-end and far-end crosstalk","",
                     f"A {bench['drive_v']:g} V, {bench['rise_time_ps']:g} ps edge drives {analysis['aggressor']} "
                     f"from the {near} end. {victim} is quiet. The modeled parallel section is "
                     f"{analysis['section']['uniform_length_mm']:.3f} mm long.","",
                     "| Victim terminal | Peak (mV) | dB relative to source step | Mesh shift (mV) | Limit (mV) | Guarded margin (mV) |",
                     "|---|---:|---:|---:|---:|---:|"])
        for end,key in [("near","next"),("far","fext")]:
            val=analysis["checks"][key]
            anchor=analysis["ports"][victim][end]["anchor"]
            rows.append(f"| {end} ({anchor}) | {val['peak_mv']:.3f} | {val['db_re_source_step']:.2f} | "
                        f"{val['mesh_delta_mv']:.3f} | {val['limit_mv']:g} | {val['guarded_margin_mv']:.3f} |")
        rows.extend(["",analysis["scope"]])


def checked_run(args, **kw):
    return worker_process.run([str(v) for v in args], capture_output=True, text=True, errors="replace", **kw)


def manufacturing_report(rows,analysis):
    if analysis["name"]=="dfm" and analysis.get("assembly"):
        rows.extend(["","### Assembly balance","","| Part | Copper imbalance | Pad imbalance | Estimated paste imbalance | Allowed |",
                     "|---|---:|---:|---:|---:|"])
        for part in analysis["assembly"]:
            values=part["imbalance"]
            rows.append(f"| {part['ref']} | {values['escape_copper_mm2']:.1%} | {values['pad_area_mm2']:.1%} | "
                        f"{values['paste_area_estimate_mm2']:.1%} | {part['limit']:.1%} |")
    if analysis["name"]=="dft" and "selected" in analysis:
        rows.extend(["","### Test access","","| Net | Test pad | Side | Exposed diameter (mm) |","|---|---|---|---:|"])
        for p in analysis["selected"]:
            rows.append(f"| {p['net']} | {p['pad']} | {p['side']} | {p['exposed_diameter_mm']:g} |")
        for net in analysis["missing_nets"]:
            rows.append(f"| {net} | No eligible contact | {analysis['side']} | — |")
    if analysis["name"]=="via_design" and analysis.get("counts"):
        rows.extend(["","### Via connections","","| Net | Thermal | Ground stitching | Signal transitions | Other |",
                     "|---|---:|---:|---:|---:|"])
        for net,count in analysis["counts"].items():
            rows.append(f"| {net} | {count['thermal']} | {count['stitch']} | "
                        f"{count['signal_transition']} | {count['unclassified']} |")
        if analysis.get("connections"):rows.append("")
        for p in analysis.get("connections",[]):
            spokes=f", {p['sampled_spokes']} sampled spokes" if p.get("style")=="thermal" else ""
            rows.append(f"- {p['pad']} to {p['layer']} on {p['net']} uses {p['style']} relief{spokes}." if p['style']=="thermal"
                        else f"- {p['pad']} to {p['layer']} on {p['net']} uses a {p['style']} connection.")


def check(cli, path, out, schematic=False, parity=True):
    args = ["sch","erc"] if schematic else ["pcb","drc","--all-track-errors"]
    if not schematic and parity: args.append("--schematic-parity")
    result = checked_run([cli,*args,"--format","json","--severity-warning","--severity-error",
                          "--exit-code-violations","-o",out,path])
    if result.returncode not in (0,5) or not out.exists():
        raise RuntimeError("KiCad check failed: "+(result.stderr or result.stdout)[-2000:])
    report = json.loads(out.read_text(encoding="utf-8-sig"))
    required = ["sheets"] if schematic else ["violations","unconnected_items"]+(["schematic_parity"] if parity else [])
    if any(key not in report for key in required):
        raise ValueError("Incomplete KiCad report: "+str(out))
    violations = ([v for sheet in report["sheets"] for v in sheet["violations"]] if schematic else
                  [v for key in required for v in report[key]])
    return dict(exit=result.returncode,errors=sum(v["severity"]=="error" for v in violations),
                warnings=sum(v["severity"]=="warning" for v in violations),
                physical_errors=sum(v["severity"]=="error" for v in report.get("violations",[])),
                physical_warnings=sum(v["severity"]=="warning" for v in report.get("violations",[])),
                open_connections=len(report.get("unconnected_items",[])),parity=len(report.get("schematic_parity",[])))


def snapshot(source, dest, output):
    research=(Path(__file__).resolve().parent/"tool-data").resolve()
    def ignore(folder, names):
        return [n for n in names if (Path(folder)/n).resolve() in {research,output} or n in
                {".git","__pycache__","boardlab-runs"} or ((Path(folder)/n)/"timeline.js").is_file()
                or n.endswith((".kicad_prl",".lck","-backups"))]
    shutil.copytree(source,dest,ignore=ignore)


def monitor(cmd,logfile,frames,live,label):
    seen=set()
    with logfile.open("w",encoding="utf-8") as log:
        proc=worker_process.popen(cmd,stdout=log,stderr=subprocess.STDOUT)
        try:
            while True:
                ended=proc.poll() is not None
                for frame in sorted(frames.iterdir()):
                    if frame.suffix in (".kicad_pcb",".kicad_sch") and frame not in seen:
                        live.capture(frame,label+" · "+frame.stem)
                        seen.add(frame)
                if ended: return proc.returncode
                time.sleep(0.2)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def run(args, output, cli, live, report):
    import pcbnew
    from sim_suite import run_analyses
    from route_board import width_rule_holds, length_ok, length_mm
    source = args.board.resolve(strict=True)
    if source.suffix.lower() in {".prjpcb",".schdoc",".pcbdoc"}:
        import altium_project
        profile=args.config or source.parent/"boardlab.json"
        config=json.loads(profile.read_text(encoding="utf-8-sig")) if args.config or profile.is_file() else {}
        stage=getattr(args,"stage",None) or config.get("stage","auto")
        native_args=copy.copy(args)
        native_args.board=altium_project.prepare(source,output,stage,config,cli,live,report)
        native_args.config=output/"altium-analysis-profile.json"
        save(native_args.config,config)
        run(native_args,output,cli,live,report)
        altium_project.publish(output,report,cli,live)
        return
    if source.suffix.lower()==".json":
        frames=output/"authoring-frames"
        frames.mkdir()
        generated=output/"generated"
        live.emit("Generating schematic and placement",detail=source.name)
        cmd=[sys.executable,str(Path(__file__).with_name("synthesize.py")),str(source),str(generated),"--frames",str(frames)]
        code=monitor(cmd,output/"synthesis.log",frames,live,"Authoring")
        if code:raise RuntimeError((output/"synthesis.log").read_text(errors="replace")[-1600:])
        source,=generated.glob("*.kicad_pcb")
    project = source.parent
    profile=args.config or project/"boardlab.json"
    config = json.loads(profile.read_text(encoding="utf-8-sig")) if args.config or profile.is_file() else {}
    unknown = set(config)-{"analyses","required","routing","variants","mode","stage","optimizer","placement","schematic"}
    if unknown:
        raise ValueError("Unknown configuration keys: "+", ".join(sorted(unknown)))
    mode=config.get("mode","optimize")
    if mode not in ("analyze","optimize") or (mode=="analyze" and "variants" in config):
        raise ValueError("Choose mode 'analyze' for the saved layout or 'optimize' for routing variants")
    report["mode"]=mode
    stage=getattr(args,"stage",None) or config.get("stage","auto")
    if stage not in ("auto","schematic","placement","routing","verification"):
        raise ValueError("Invalid design stage")
    if source.suffix==".kicad_pro":
        board=source.with_suffix(".kicad_pcb")
        source=board if board.is_file() and stage!="schematic" else source.with_suffix(".kicad_sch")
    if stage=="schematic": source=source.with_suffix(".kicad_sch")
    if source.suffix==".kicad_sch" and stage not in ("auto","schematic"):
        source=source.with_suffix(".kicad_pcb")
    if not source.is_file(): raise ValueError(f"No saved design for the selected stage: {source}")
    if source.suffix==".kicad_sch":
        from schematic_stage import run_schematic
        run_schematic(source,config,output,cli,live,report)
        return
    if source.suffix!=".kicad_pcb":raise ValueError("Select a KiCad schematic, board, project or circuit recipe")
    if stage=="auto": stage="routing"
    report["stage"]=stage
    optimize=config.get("optimizer",{})
    limit,goals=search.settings(optimize)
    sch = source.with_suffix(".kicad_sch")
    has_sch=sch.is_file()
    if stage=="verification" and not has_sch:
        raise ValueError("Full verification needs the root schematic with the same basename. Use routing or placement for a board-only run.")
    baseline = output/"baseline"
    inputs=output/"input"
    snapshot(project,inputs,output)
    shutil.copytree(inputs,baseline)
    if has_sch:
        live.capture(baseline/sch.name,"Schematic")
        live.emit("Checking schematic")
        report["erc"] = check(cli,baseline/sch.name,output/"erc.json",True)
    else:
        report["erc"]=None
    report["kicad"] = pcbnew.GetBuildVersion()
    best = None
    requested=config.get("required",["layout","spice"])
    if not isinstance(requested,list) or not all(isinstance(item,str) and item for item in requested):
        raise ValueError("required must be a list of analysis names")
    required = set(requested)
    simconfig = copy.deepcopy(config.get("analyses",{}))
    engineering_checks=("impedance","emi","immunity","thermal","ground_loop","ground_noise","crosstalk","dfm","dft","via_design")
    supported={"kicad_cli","kicad_python","timeout_s","spice","pdn","ltspice","kipi_dc","trace_dc","xyce","gerber2ems",*engineering_checks,
               "copper_um","max_length_mm","max_resistance_ohm","matched_groups","layer_z_mm","via_plating_um"}
    if set(simconfig)-supported:raise ValueError("Unsupported analyses/settings: "+", ".join(sorted(set(simconfig)-supported)))
    for name in engineering_checks:
        if name in simconfig and simconfig[name] is not False:
            if not isinstance(simconfig[name],dict) or not simconfig[name]:
                raise ValueError(f"analyses.{name} requires a nonempty settings object or false")
            required.add(name)
    if simconfig.get("pdn"): required.add("pdn")
    if simconfig.get("spice"): required.add("spice")
    if any(k in simconfig for k in ("max_length_mm","max_resistance_ohm","matched_groups","trace_dc")): required.add("layout")
    if simconfig.get("kipi_dc"): required.add("kipi_dc")
    if isinstance(simconfig.get("ltspice"),dict): required.add("ltspice")
    for name in ("xyce","gerber2ems"):
        if isinstance(simconfig.get(name),dict):required.add(name)
    if config.get("placement"):required.add("placement")
    if optimize.get("pair_gaps_mm") and not simconfig.get("crosstalk"):
        raise ValueError("pair_gaps_mm requires a crosstalk profile naming the two nets and reference plane")
    deferred=set()
    if stage=="placement":
        deferred.add("route completion")
        incoming=pcbnew.LoadBoard(str(baseline/source.name))
        traces={t.GetNetname() for t in incoming.GetTracks() if t.GetClass()!="PCB_VIA"}
        filled={z.GetNetname() for z in incoming.Zones() if not z.GetIsRuleArea() and z.IsFilled()}
        copper=traces|filled
        def awaiting(net,available):
            return bool(net and incoming.FindNet(net)) and net not in available
        for name in ("thermal","ground_noise"):
            if simconfig.get(name) and awaiting(simconfig[name].get("net"),copper):deferred.add(name)
        if simconfig.get("emi") and awaiting(simconfig["emi"].get("path",{}).get("net"),traces):deferred.add("emi")
        if simconfig.get("crosstalk") and all(incoming.FindNet(simconfig["crosstalk"].get(k,"")) for k in ("aggressor","victim")) and any(
                awaiting(simconfig["crosstalk"].get(k),traces) for k in ("aggressor","victim")):
            deferred.add("crosstalk")
        impedance_nets=[n for line in (simconfig.get("impedance") or {}).get("lines",[])
                        for n in (line.get("pair") or [line.get("net")])]
        if impedance_nets and all(n and incoming.FindNet(n) for n in impedance_nets) and any(
                awaiting(n,traces) for n in impedance_nets):deferred.add("impedance")
        if not copper:
            deferred.update(k for k in ("kipi_dc","gerber2ems","ground_loop",*search.LAYOUT_SETTINGS) if k in simconfig)
        if not traces:
            deferred.add("layout")
    if not has_sch:
        deferred.update({"ERC","schematic parity"})
        for key in ("spice","ltspice","xyce","immunity"):
            if (key in required or key in simconfig or key=="spice") and not (
                key in ("spice","xyce") and isinstance(simconfig.get(key),dict) and simconfig[key].get("netlist")):
                deferred.add(key)
    for key in deferred:
        simconfig.pop(key,None)
    if "spice" in deferred: simconfig["spice"]=False
    goal_checks={"max_rise_c":"thermal","min_emi_margin_db":"emi","max_ground_noise_mv":"ground_noise","max_ground_shift_mv":"ground_noise",
                 "max_loop_ma":"ground_loop","max_next_mv":"crosstalk","max_fext_mv":"crosstalk"}
    deferred_goals={g for g in goals if goal_checks.get(g) in deferred}
    if stage=="placement" and not copper and "max_dc_drop_v" in goals and deferred.intersection({"trace_dc","kipi_dc"}):
        deferred_goals.add("max_dc_drop_v")
    goals={key:value for key,value in goals.items() if key not in deferred_goals}
    deferred.update("objective "+g for g in deferred_goals)
    required-=deferred
    report["deferred"]=sorted(deferred)
    report["required_analyses"] = sorted(required)
    moves=[]
    if config.get("placement"):
        from placement_suite import placement_options
        opts=placement_options(baseline/source.name,config["placement"])
        if opts["status"]!="pass":raise ValueError(opts["detail"])
        moves=opts["moves"]
    def evaluate(label,folder,route_result=None,rules=None,parent=None,action=None,via_variant=None):
        nonlocal best
        board = folder/source.name
        simout = folder/"analysis"
        simout.mkdir()
        def progress(title,detail):
            live.emit(label+" · "+title,detail=detail)
        impedance=None
        if simconfig.get("impedance"):
            from impedance_suite import measure_impedance, tune_impedance
            impedance_dir=simout/"impedance"
            impedance_dir.mkdir()
            try:
                if action is None or action["kind"] not in ("route","impedance"):
                    live.emit(label+" · measuring incoming trace impedance")
                    impedance=measure_impedance(board,impedance_dir,simconfig["impedance"],on_progress=progress)
                else:
                    live.capture(board,label+" · before impedance tuning")
                    live.emit(label+" · solving trace widths and differential gap")
                    tuned=impedance_dir/board.name
                    impedance=tune_impedance(board,tuned,impedance_dir,simconfig["impedance"],cli,on_progress=progress)
                    if impedance["status"]=="pass":
                        os.replace(tuned,board)
            except Exception as exc:
                impedance=dict(name="impedance",status="error",detail=str(exc))
        live.capture(board,label+" · layout")
        checks = check(cli,board,folder/"drc.json",parity=has_sch)
        b = pcbnew.LoadBoard(str(board))
        tracks = list(b.GetTracks())
        length = length_mm(tracks)
        vias = sum(t.GetClass()=="PCB_VIA" for t in tracks)
        live.emit(label+" · electrical analysis",detail=f"{checks['open_connections']} open connections, {length:.2f} mm copper")
        cfg = copy.deepcopy(simconfig)
        cfg["kicad_cli"] = str(cli)
        for name in ("spice","xyce"):
            if isinstance(cfg.get(name),dict) and cfg[name].get("netlist"):
                cfg[name]["netlist"] = str((folder/cfg[name]["netlist"]).resolve())
        if isinstance(cfg.get("ltspice"),dict) and cfg["ltspice"].get("model_dir"):
            cfg["ltspice"]["model_dir"] = str((folder/cfg["ltspice"]["model_dir"]).resolve())
        analyses = run_analyses(board,folder/sch.name if has_sch else None,simout,cfg,on_progress=progress,via_variant=via_variant,stage=stage)
        if config.get("placement"):
            from placement_suite import check_placement
            additions=[item["reference"] for item in (cfg.get("dft") or {}).get("repairs",[]) if "reference" in item]
            analyses.append({"name":"placement",**check_placement(baseline/source.name,board,config["placement"],allowed_additions=additions)})
        if impedance is not None: analyses.insert(0,impedance)
        if isinstance(cfg.get("ltspice"),dict):
            from ltspice_suite import run_ltspice
            live.emit(label+" · LTspice batch started")
            analyses.append(run_ltspice(folder/sch.name,simout,{"kicad_cli":str(cli),**cfg["ltspice"]}))
        save(simout/"analyses.json",analyses)
        for a in analyses:
            live.emit(label+" · "+a["name"]+" "+a["status"],detail=str(a.get("detail","")))
            if a["name"]=="thermal" and a.get("thermal_image"):
                live.emit(label+" · thermal hotspot",asset=Path(a["thermal_image"]),detail=a["detail"])
                sweep=a["sweep"]
                currents=[point["a"] for point in sweep]
                save(simout/"thermal-curves.json",dict(x_label="Current (A)",y_label="Peak temperature rise (°C)",
                     series=[dict(name="Simulated rise",x=currents,y=[point["rise_c"] for point in sweep]),
                             dict(name="Design limit",x=[min(currents),max(currents)],y=[a["max_rise_c"]]*2)]))
        for curves in sorted(simout.glob("*-curves.json")):
            live.emit(label+" · "+curves.stem,data=json.loads(curves.read_text(encoding="utf-8")))
        passed = {a["name"] for a in analyses if a["status"]=="pass"}
        layout = next((a.get("nets",{}) for a in analyses if a["name"]=="layout"),{})
        rule_misses=[]
        for net,policy in ((rules or {}).get("nets",{}) if stage!="placement" else {}).items():
            m=layout.get(net,{})
            widths=m.get("widths_mm",[])
            if (not m or not widths or not width_rule_holds(b,net,policy) or
                not length_ok(m["total_trace_mm"],policy)):
                rule_misses.append(net)
        issues = (len(required-passed)+len(rule_misses)+int(bool(route_result and route_result["status"]!="routed"))
                  +sum(a["status"] in ("fail","error") and a["name"] not in required for a in analyses))
        resistance=sum(layout.get(net,{}).get("series_trace_ohm_at_20c") or 0
                       for net in simconfig.get("max_resistance_ohm",{}))
        dc_drops=[]
        for analysis in analyses:
            if analysis["name"]=="layout":
                for network in analysis.get("trace_dc",[]):
                    dc_drops.extend(network.get("load_drop_v",{}).values())
            if analysis["name"]=="kipi_dc":
                dc_drops.extend(load["drop_v"] for load in analysis.get("loads",[]) if load.get("drop_v") is not None)
        worst_drop=max(dc_drops,default=0.0)
        if stage=="placement":
            hard=(checks["physical_errors"],0,checks["parity"],issues,checks["physical_warnings"],False)
        else:
            hard=(checks["errors"],checks["open_connections"],checks["parity"],issues,checks["warnings"],checks["exit"]!=0)
        entry = dict(label=label,board=str(board.relative_to(output)),drc=checks,analyses=analyses,
                     length_mm=round(length,4),vias=vias,worst_dc_drop_v=worst_drop if dc_drops else None,
                     unmet=sorted(required-passed),unmet_net_rules=rule_misses,routing=route_result,
                     parent=parent["label"] if parent else None,action=action,via_variant=via_variant,
                     routing_rules=rules or {},pin_span_mm=round(search.pin_span(b),6))
        entry["goals"],goal_rank=search.goal_score(goals,search.measurements(entry))
        findings=sum(len(a.get("findings",[])) for a in analyses if a["status"]=="fail")
        residual=search.constraint_distance(analyses)
        errors=sum(a["status"]=="error" for a in analyses)
        rank=(*hard,errors,*goal_rank,findings,residual,round(worst_drop,9),round(resistance,8),
              entry["pin_span_mm"] if stage=="placement" else 0,vias,round(length,6))
        entry["rank"]=rank
        report["candidates"].append(entry)
        prior_pass={a["name"] for a in best["analyses"] if a["name"] in required and a["status"]=="pass"} if best else set()
        entry["regressed_checks"]=sorted(prior_pass-passed)
        if best and stage!="placement" and checks["open_connections"]>best["drc"]["open_connections"]:
            entry["regressed_checks"].append("connectivity")
        if best and checks["parity"]>best["drc"]["parity"]:
            entry["regressed_checks"].append("schematic parity")
        if best is None or (rank<best["rank"] and not entry["regressed_checks"]):
            best=entry
        live.emit(label+" · evaluated",detail=f"Current selection: {best['label']}")
        return entry

    initial=evaluate("Baseline",baseline,rules=config.get("routing"))
    variants=config.get("variants",[{},{"fillet_radius_mm":0.4}])
    if not isinstance(variants,list) or not variants or not all(isinstance(v,dict) for v in variants):
        raise ValueError("variants must list routing configuration objects")
    iterations=[]
    seen=set()
    def try_action(parent,action):
        # Every physical edit starts on a private copy of the retained geometry.
        nonlocal best
        kind=action["kind"]
        i=len(iterations)+1
        folder=output/f"candidate-{i}"
        label=f"Candidate {i}"
        record=dict(iteration=i,parent=parent["label"],action=action,candidate=label)
        iterations.append(record)
        seen.add((parent["label"],search.action_key(action)))
        shutil.copytree(inputs,folder)
        board=folder/source.name
        shutil.copy2(output/parent["board"],board)
        rules=copy.deepcopy(parent["routing_rules"])
        variant=parent["via_variant"]
        result=None
        live.emit(label+" · "+kind,detail="Starting from "+parent["label"])
        def ensure_applied(value):
            if value["status"]!="pass":raise ValueError(value["detail"])
        try:
            reroute=False
            job_rules=rules
            if kind=="route":
                rules=search.merge_rules(rules,action["rules"])
                job_rules=rules
                reroute=True
            elif kind=="width":
                net=action["net"]
                rules=search.merge_rules(rules,{"nets":{net:{"width_mm":action["width_mm"]}}})
                if optimize.get("width_mode")=="in_place":
                    record["edited_tracks"]=search.resize_existing_copper(board,net,action["width_mm"])
                else:
                    job_rules={**rules,"optimize_existing":True,"only_nets":[net]}
                    reroute=True
            elif kind=="placement":
                from placement_suite import apply_placement
                applied=apply_placement(board,config["placement"],action["move"])
                ensure_applied(applied)
                record["affected_nets"]=applied["affected_nets"]
                reroute=bool(applied["affected_nets"]) and stage!="placement"
                job_rules={**rules,"only_nets":applied["affected_nets"],"backend":"native"}
            elif kind=="via_design":
                from via_suite import apply_via_design
                variant=action.get("variant")
                ensure_applied(apply_via_design(board,simconfig["via_design"],variant=variant,stage=stage))
            elif kind=="pair_gap":
                from coupled_gap import apply_coupled_gap
                ensure_applied(apply_coupled_gap(board,simconfig["crosstalk"],action["gap_mm"],cli))
            elif kind in ("dfm","dft"):
                if kind=="dfm":
                    from dfm_suite import apply_dfm_fixes as repair
                else:
                    from dft_suite import apply_dft_fixes as repair
                work=folder/("repair-"+kind)
                work.mkdir()
                repaired=work/board.name
                ensure_applied(repair(board,repaired,work,simconfig[kind],cli))
                os.replace(repaired,board)
            if reroute:
                save(folder/"routing.json",job_rules)
                frames=folder/"route-frames"
                frames.mkdir()
                routed=folder/"route-output"/source.name
                cmd=[sys.executable,str(Path(__file__).with_name("route_board.py")),str(board),str(routed),
                     "--rules",str(folder/"routing.json"),"--frames",str(frames),"--report",str(folder/"routing-result.json")]
                code=monitor(cmd,folder/"router.log",frames,live,label+" · route")
                if code or not routed.is_file():
                    log=folder/"router.log"
                    report["routing_errors"].append(dict(candidate=label,log=log.relative_to(output).as_posix()))
                    raise ValueError(worker_process.failure_message(code,log.read_text(encoding="utf-8",errors="replace")))
                result=json.loads((folder/"routing-result.json").read_text(encoding="utf-8-sig"))
                os.replace(routed,board)
            current=evaluate(label,folder,result,rules,parent,action,variant)
            record.update(retained=current is best,unmet=current["unmet"],goals=current["goals"],
                          regressed_checks=current["regressed_checks"])
        except (OSError,ValueError,RuntimeError,KeyError,subprocess.SubprocessError) as exc:
            record.update(retained=False,error=str(exc))
            live.emit(label+" · rejected",detail=str(exc))
        save(output/"iterations.json",iterations)

    def acceptable(entry):
        return (not any(entry["rank"][:6]) and all(g["status"]=="pass" for g in entry["goals"].values())
                and (not has_sch or not report["erc"]["exit"]))
    reason="analysis_only"
    if mode=="optimize":
        # Preserve explicit candidate comparisons from the input board.
        allow_routes=optimize.get("width_mode")!="in_place" or "variants" in config or config.get("routing",{}).get("optimize_existing")
        seeds=variants if allow_routes and stage!="placement" and ("variants" in config or initial["drc"]["open_connections"] or
              initial["unmet_net_rules"] or config.get("routing",{}).get("optimize_existing")) else []
        for change in seeds[:limit]:
            try_action(initial,{"kind":"route","rules":change})
        while True:
            if goals and acceptable(best):
                reason="targets_met"
                break
            choices=search.neighbors(best,config,variants,moves,stage)
            def useful(a):
                if (best["label"],search.action_key(a)) in seen:return False
                if a["kind"]=="route" and not allow_routes:return False
                if a["kind"]=="route" and not (best["drc"]["open_connections"] or best["unmet_net_rules"] or
                      a["rules"].get("optimize_existing") or config.get("routing",{}).get("optimize_existing")):
                    return False
                return True
            action=next((a for a in choices if useful(a)),None)
            if action is None:
                reason="neighborhood_exhausted"
                break
            if len(iterations)>=limit:
                reason="iteration_limit"
                break
            try_action(best,action)
    report["optimization"]=dict(stop_reason=reason,iterations=iterations,max_iterations=limit,goals=best["goals"])
    report["selected"] = best["board"]
    report["status"] = ("stage_passed" if deferred else "passed") if acceptable(best) else "needs_review"
    live.emit("Completed · "+report["status"],detail=best["board"])


def main(*, worker=False):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("board",type=Path)
    parser.add_argument("--out",type=Path,required=True,help="New, exclusive run directory")
    parser.add_argument("--config",type=Path)
    parser.add_argument("--stage",choices=["auto","schematic","placement","routing","verification"])
    parser.add_argument("--view",action="store_true")
    args=parser.parse_args()
    output=args.out.resolve()
    if not worker:
        output.mkdir(parents=True,exist_ok=False)
        live=Timeline(output,Path(sys.executable).with_name("kicad-cli"))
        if args.view: webbrowser.open((output/"viewer.html").as_uri())
        log=output/"worker.log"
        command=[sys.executable,"-u","-X","faulthandler",str(Path(__file__).resolve()),"--boardlab-worker",
                 str(args.board),"--out",str(output)]
        if args.config: command.extend(["--config",str(args.config)])
        if args.stage: command.extend(["--stage",args.stage])
        with log.open("w",encoding="utf-8") as stream:
            child=worker_process.run(command,stdout=stream,stderr=subprocess.STDOUT)
        if child.returncode not in (0,2) or not (output/"report.json").is_file():
            with log.open("rb") as stream:
                stream.seek(max(0,stream.seek(0,os.SEEK_END)-65536))
                detail=worker_process.failure_message(child.returncode,stream.read().decode("utf-8","replace"))
            save(output/"report.json",dict(status="error",error=detail,worker_log="worker.log"))
            (output/"report.md").write_text("# BoardLab worker error\n\n"+detail+"\n\n[Worker log](worker.log)\n",encoding="utf-8")
            if (output/"timeline.json").is_file():
                live.events=json.loads((output/"timeline.json").read_text(encoding="utf-8"))
            live.emit("Worker stopped",detail=detail)
            print(detail,file=sys.stderr)
            return 2
        result=json.loads((output/"report.json").read_text(encoding="utf-8"))
        print(result["status"],output/"report.json")
        return child.returncode
    worker_process.prepare_kicad_worker()
    cli=Path(sys.executable).with_name("kicad-cli.exe" if os.name=="nt" else "kicad-cli")
    live=Timeline(output,cli)
    report=dict(status="error",candidates=[],routing_errors=[])
    try:
        run(args,output,cli,live,report)
    except Exception as exc:
        report["error"]=str(exc)
        (output/"error.log").write_text(traceback.format_exc(),encoding="utf-8")
        live.emit("Stopped",detail=str(exc))
    save(output/"report.json",report)
    rows=["# BoardLab verification report","",f"**{report['status']}**",""]
    if "error" in report: rows.append(report["error"])
    if "selected" in report and report.get("stage")=="schematic":
        winner=next(c for c in report["candidates"] if c["schematic"]==report["selected"])
        rows.extend([f"Selected [schematic]({report['selected']}).","",f"ERC errors: {winner['erc']['errors']}. "
                     f"ERC warnings: {winner['erc']['warnings']}.","","| Revision | Change | Unmet analyses |",
                     "|---|---|---|"])
        for c in report["candidates"]:
            a=c["action"]
            rows.append(f"| {c['label']} | "+(f"{a['ref']} = {a['value']}" if a else "Input")+" | "+", ".join(c["unmet"])+" |")
        rows.extend(["","### Selected simulation results",""])
        for a in winner["analyses"]:
            if a["name"] in report["required_analyses"]:
                rows.append(f"- {a['name']} — {a['status']}. {a['detail']}")
                for name,v in a.get("vectors",{}).items():
                    if a["name"]=="spice": rows.append(f"  - {name} ranged from {v['min']:.6g} to {v['max']:.6g}.")
    elif "selected" in report:
        erc=report["erc"]
        rows.extend(["Selected board: ["+report["selected"]+"]("+Path(report["selected"]).as_posix()+")","",
                     f"Schematic ERC: {erc['errors']} errors, {erc['warnings']} warnings." if erc else "Schematic ERC deferred.","",
                     "| Candidate | Opens | Physical DRC errors | Physical DRC warnings | Parity findings | Copper (mm) | Vias | Worst modeled DC drop (mV) |",
                     "|---|---:|---:|---:|---:|---:|---:|---:|"])
        for c in report["candidates"]:
            d=c["drc"]
            drop=c.get("worst_dc_drop_v")
            measured=f"{1000*drop:.6g}" if drop is not None else "—"
            rows.append(f"| {c['label']} | {d['open_connections']} | {d['physical_errors']} | {d['physical_warnings']} | {d['parity']} | {c['length_mm']:.3f} | {c['vias']} | {measured} |")
        winner=next(c for c in report["candidates"] if c["board"]==report["selected"])
        rows.extend(["","## Selected candidate analyses",""])
        for a in winner["analyses"]: rows.append(f"- **{a['name']} — {a['status']}**. {a['detail']}")
        for a in winner["analyses"]:
            interference_report(rows,a)
            manufacturing_report(rows,a)
            if a["name"]=="impedance" and a.get("lines"):
                baseline=next((r for r in report["candidates"][0]["analyses"] if r["name"]=="impedance"),{})
                initial={tuple(line["nets"]):line for line in baseline.get("lines",[])}
                rows.extend(["","### Controlled impedance","",
                             "| Net | Target (Ω) | Input (Ω) | Selected (Ω) | Width (mm) | Edge gap (mm) | Mesh shift (Ω) |",
                             "|---|---:|---:|---:|---:|---:|---:|"])
                for line in a["lines"]:
                    nets=tuple(line["nets"])
                    before=initial.get(nets,{}).get("impedance_ohm")
                    fmt=lambda value: "—" if value is None else f"{value:.3f}"
                    rows.append("| "+" | ".join([" / ".join(nets),fmt(line["target_ohm"]),fmt(before),
                                 fmt(line["impedance_ohm"]),fmt(line["width_mm"]),fmt(line["gap_mm"]),
                                 fmt(line["refinement_delta_ohm"])])+" |")
                rows.extend(["",a["scope"]])
            if a["name"]=="emi" and a.get("conducted"):
                rows.extend(["","### Emissions screening","",
                             "| Receiver | Frequency (MHz) | Applied RMS current (mA) | Predicted level | Limit | Margin (dB) |",
                             "|---|---:|---:|---:|---:|---:|"])
                for kind,key,unit in [("conducted","dbuv","dBµV"),("radiated","dbuv_m","dBµV/m")]:
                    for line in a[kind]["lines"]:
                        rows.append(f"| {kind} | {line['hz']/1e6:g} | {line['current_rms_a']*1e3:g} | "
                                    f"{line[key]:.2f} {unit} | {line['limit_'+key]:.2f} {unit} | {line['margin_db']:.2f} |")
                rows.extend(["",a["excitation_source"],"",a["detector"]+" "+a["scope"]])
            if a["name"]=="thermal" and a.get("operating"):
                high=a["capacity_upper_a"]
                cap=(f"{a['capacity_lower_a']:.3f}–{high:.3f} A" if high is not None else
                     f"at least {a['capacity_lower_a']:.3f} A")
                img=Path(a["thermal_image"]).relative_to(output).as_posix()
                rows.extend(["","### Steady-state copper current","",
                             f"At {a['ambient_c']:g} °C ambient and {a['airflow_m_s']:g} m/s airflow, the modeled "
                             f"{a['max_rise_c']:g} °C-rise capacity of {a['net']} on the {a['grid_mm']:g} mm grid is **{cap}**. "
                             f"The operating hotspot reaches {a['operating']['peak_c']:.2f} °C. [Temperature map]({img})",
                             "",a["model_scope"]])
        rows.extend(["","Required analyses: "+", ".join(report["required_analyses"]),
                     "","Solver limits, model assumptions and full measurements are in [report.json](report.json).",
                     "","[Live view and replay](viewer.html)"])
    if "optimization" in report:
        opt=report["optimization"]
        rows.extend(["","## Optimization","",f"Stage: {report['stage']}. Stop condition: {opt['stop_reason']}. "
                     f"Evaluated {len(opt['iterations'])} edit attempts with a budget of {opt['max_iterations']}."])
        if opt["iterations"]:
            rows.extend(["","| Parent | Candidate | Edit | Retained |","|---|---|---|---|"])
            for i in opt["iterations"]:
                what=json.dumps(i["action"],ensure_ascii=False).replace("|","\\|")
                why=i.get("error","").strip().replace("\n"," ").replace("|","\\|")[:180]
                rows.append(f"| {i['parent']} | {i['candidate']} | {what} | "+("Yes" if i["retained"] else "No")+
                            (f" — {why}" if why else "")+" |")
        for name,g in opt["goals"].items():
            rows.append(f"- {name}: {g['measured']} (target {g['target']}, {g['status']}).")
        if report.get("deferred"):rows.extend(["","Deferred at this stage: "+", ".join(report["deferred"])+"."])
        rows.extend(["","[Full measurements](report.json) · [Visual replay](viewer.html)"])
    if "altium" in report:
        imported=report["altium"]
        rows.extend(["","## Altium project","",f"Source file: `{Path(imported['source']).name}`."])
        if (output/"altium-import.json").is_file():
            rows.extend(["","[Import measurements, source hashes and converter diagnostics](altium-import.json)"])
        geometry=imported["imports"].get("pcb",{}).get("converted",{})
        if imported["imports"]:rows.append("")
        if geometry:
            rows.append(f"- PCB import: {geometry['footprints']} footprints, {geometry['segments']} straight tracks, "
                        f"{geometry['arcs']} routed arcs and {geometry['vias']} vias.")
        sch_import=imported["imports"].get("schematic",{})
        if sch_import:
            rows.append(f"- Schematic import: {sch_import['components']} components, {sch_import['nets']} nets "
                        f"and {sch_import['pin_nodes']} connected pin entries.")
        links=imported.get("pin_comparison")
        if links:
            groups=links["complete_pin_sets"]
            rows.append(f"- {len(groups['exact_membership_aliases'])} differently named net pairs have identical "
                        f"sets of component pins. {len(groups['schematic_split_across_pcb_nets'])} groups split "
                        f"and {len(groups['pcb_merges_schematic_nets'])} merge across the two representations.")
            if links["only_in_schematic"]:rows.append("- Schematic-only references: "+", ".join(links["only_in_schematic"])+".")
            if links["only_in_pcb"]:rows.append("- PCB-only references: "+", ".join(links["only_in_pcb"])+".")
        rows.extend(["",imported["scope"]])
        if imported.get("unavailable_references"):
            rows.append(f"Unavailable linked documents or libraries: {len(imported['unavailable_references'])}. See the import record.")
        result=imported.get("write_back")
        if report.get("selected_altium"):
            import urllib.parse
            path=report["selected_altium"]
            rows.extend(["",f"Native output ({result['status']}): [{Path(path).name}]({urllib.parse.quote(path)})."])
        elif result:
            rows.extend(["","Native output requires review. "+result.get("error","")])
        else:
            rows.extend(["","Native write-back was not run."])
    (output/"report.md").write_text("\n".join(rows)+"\n",encoding="utf-8")
    print(report["status"],output/"report.json")
    return 0 if report["status"] in ("passed","stage_passed") else 2

if __name__=="__main__":
    worker=sys.argv[1:2]==["--boardlab-worker"]
    if worker: del sys.argv[1]
    sys.exit(main(worker=worker))
