"""Bounded, measured neighborhood search for editable KiCad designs."""
import copy
import json
import math


# A positive direction denotes a minimum. All other objectives are maxima.
GOALS = {"max_rise_c":-1, "max_next_mv":-1, "max_fext_mv":-1, "max_ground_noise_mv":-1, "max_ground_shift_mv":-1,
         "max_loop_ma":-1, "min_emi_margin_db":1, "max_dc_drop_v":-1, "max_vias":-1,
         "max_copper_mm":-1, "max_pin_span_mm":-1}
BOARD_CHECKS = {"impedance","emi","immunity","thermal","ground_loop","ground_noise","crosstalk",
                "gerber2ems","kipi_dc","dfm","dft","via_design","placement"}
LAYOUT_SETTINGS = {"max_length_mm","max_resistance_ohm","matched_groups","trace_dc"}


def settings(config):
    if not isinstance(config,dict) or set(config)-{"max_iterations","goals","width_steps_mm","pair_gaps_mm","width_mode"}:
        raise ValueError("Invalid optimizer settings")
    if config.get("width_mode","reroute") not in ("reroute","in_place"):
        raise ValueError("width_mode must be reroute or in_place")
    limit=config.get("max_iterations",24)
    if type(limit)!=int or limit<1:
        raise ValueError("optimizer.max_iterations must be a positive integer")
    goals=config.get("goals",{})
    if not isinstance(goals,dict) or set(goals)-GOALS.keys():
        raise ValueError("Unknown optimizer goal. Available goals: "+", ".join(GOALS))
    for key,v in goals.items():
        if type(v) not in (int,float) or not math.isfinite(v) or (key!="min_emi_margin_db" and v<0):
            raise ValueError(f"Invalid threshold for {key}")
    widths=config.get("width_steps_mm",{})
    if not isinstance(widths,dict) or not all(isinstance(n,str) and n for n in widths):
        raise ValueError("width_steps_mm must map named nets to allowed widths")
    for values in [*widths.values(),config.get("pair_gaps_mm",[])]:
        if not isinstance(values,list) or any(type(v) not in (int,float) or not math.isfinite(v) or v<=0 for v in values):
            raise ValueError("Search dimensions must be lists of positive values in mm")
    return limit,goals


def resize_existing_copper(path,net,width_mm):
    """Change eligible widths on a private candidate while retaining its routed path and UUIDs."""
    import pcbnew
    from route_board import pcb_save
    board=pcbnew.LoadBoard(str(path))
    copper=[t for t in board.GetTracks() if t.GetClass() in ("PCB_TRACK","PCB_ARC") and t.GetNetname()==net]
    if not copper:raise ValueError(f"{net} has no routed tracks to resize")
    width=pcbnew.FromMM(width_mm)
    changes=[t for t in copper if t.GetWidth()!=width]
    if any(t.IsLocked() for t in changes):
        raise ValueError(f"{net} includes locked copper that would need to change width")
    for trace in changes:
        trace.SetWidth(width)
    if changes:
        # An in-place width sweep is evaluated against the saved copper pours. Regenerating
        # imported Altium polygons here would change many other copper features in this trial.
        board.BuildConnectivity()
        pcb_save(board,path)
    return len(changes)


def merge_rules(base,override):
    """A variant changes only the specified settings of a net."""
    merged=copy.deepcopy(base)
    for key,value in override.items():
        if key=="nets":
            for net,policy in value.items():
                merged.setdefault("nets",{}).setdefault(net,{}).update(policy)
        else:
            merged[key]=copy.deepcopy(value)
    return merged


def pin_span(board):
    # HPWL is a placement proxy. Exclude unconnected, single-terminal and duplicate positions.
    points={}
    for pad in board.GetPads():
        if pad.GetNetCode()>0:
            p=pad.GetPosition()
            points.setdefault(pad.GetNetname(),[]).append((p.x,p.y))
    return sum(max(x)-min(x)+max(y)-min(y) for group in points.values() for x,y in [zip(*group)])/1e6


def measurements(entry):
    values={"max_vias":entry["vias"],"max_copper_mm":entry["length_mm"],
            "max_pin_span_mm":entry["pin_span_mm"],"max_dc_drop_v":entry["worst_dc_drop_v"]}
    for a in entry["analyses"]:
        if a["status"] not in ("pass","fail"):
            continue
        n=a["name"]
        if n=="thermal" and a.get("operating"):
            values["max_rise_c"]=a["operating"]["rise_c"]
        elif n=="emi":
            values["min_emi_margin_db"]=a.get("worst_margin_db")
        elif n=="crosstalk" and a.get("checks"):
            for end in ("next","fext"):
                values["max_"+end+"_mv"]=a["checks"][end]["peak_mv"]
        elif n=="ground_noise" and a.get("bounce"):
            values["max_ground_noise_mv"]=max(r["noise_mv_rms"] for r in a["bounce"]["lines"])
            if a.get("dc",{}).get("converged") and a["dc"].get("meshes"):
                values["max_ground_shift_mv"]=max(abs(m["shift_mv"]) for m in a["dc"]["meshes"])
        elif n=="ground_loop" and a.get("worst"):
            values["max_loop_ma"]=1000*a["worst"]["magnitude_a"]
    return values


def goal_score(goals,values):
    results={}
    penalties=[]
    for name,target in goals.items():
        v=values.get(name)
        present=type(v) in (int,float) and math.isfinite(v)
        miss=max(0,(target-v)*GOALS[name]) if present else None
        results[name]={"target":target,"measured":v,"status":"unavailable" if not present else ("pass" if miss==0 else "fail")}
        if present:
            penalties.append(miss/(abs(target) or 1))
    return results,(sum(r["status"]=="unavailable" for r in results.values()),
                    sum(r["status"]!="pass" for r in results.values()),round(sum(penalties),10))


def action_key(action):
    return json.dumps(action,sort_keys=True,separators=(",",":"))


def constraint_distance(analyses):
    """Preserve improvements towards limits even while a check still fails."""
    excess=[]
    def upper(value,limit):
        excess.append(max(0.,value-limit)/(abs(limit) or 1.))
    for a in analyses:
        if a["status"]!="fail":continue
        if a["name"]=="thermal" and a.get("operating"):
            upper(max(a["operating"]["rise_c"],a.get("coarser_grid_rise_c",0)),a["max_rise_c"])
        if a["name"]=="crosstalk":
            for end in a.get("checks",{}).values():upper(-end["guarded_margin_mv"]+end["limit_mv"],end["limit_mv"])
        if a["name"]=="emi" and "worst_margin_db" in a:upper(-a["worst_margin_db"],0)
        if a["name"]=="ground_loop" and a.get("worst"):
            upper(a["worst"]["magnitude_a"],a["max_circulating_a_rms"])
        if a["name"]=="ground_noise" and a.get("dc"):
            for mesh in a["dc"]["meshes"]:upper(abs(mesh["shift_mv"]),a["dc"]["limit_mv"])
            for tone in a["bounce"]["lines"]:upper(tone["noise_mv_rms"],tone["limit_mv"])
        if a["name"]=="dfm":
            for part in a.get("assembly",[]):
                for v in part.get("imbalance",{}).values():
                    if type(v) in (float,int):upper(v,part["limit"])
    return round(sum(excess),10)


def neighbors(entry,config,variants,moves,stage):
    """Repair known failures first, then explore declared physical alternatives."""
    opt=config.get("optimizer",{})
    checks={a["name"]:a for a in entry["analyses"]}
    for name in ("dfm","dft","via_design","impedance"):
        if name in checks and checks[name]["status"]!="pass":
            yield {"kind":name}
    if stage!="placement":
        for net,widths in opt.get("width_steps_mm",{}).items():
            known=checks.get("layout",{}).get("nets",{}).get(net,{}).get("widths_mm",[])
            for w in widths:
                if len(known)!=1 or abs(known[0]-w)>1e-6:
                    yield {"kind":"width","net":net,"width_mm":w}
        for gap in opt.get("pair_gaps_mm",[]):
            actual=checks.get("crosstalk",{}).get("section",{}).get("gap_mm")
            if actual is None or abs(actual-gap)>1e-6:
                yield {"kind":"pair_gap","gap_mm":gap}
    via=config.get("analyses",{}).get("via_design")
    if via:
        for name in via.get("variants",{}):
            if name!=entry.get("via_variant"):
                yield {"kind":"via_design","variant":name}
    placed=checks.get("placement",{}).get("moves",[])
    for move in moves:
        if move not in placed:yield {"kind":"placement","move":move}
    if stage!="placement":
        for change in variants:
            yield {"kind":"route","rules":change}
