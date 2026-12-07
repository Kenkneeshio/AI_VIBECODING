"""Value optimization on saved native schematic instances using KiCad ERC and ngspice."""
import json
from pathlib import Path
import re
import shutil

from optimizer_suite import BOARD_CHECKS, LAYOUT_SETTINGS, settings
from sim_suite import run_analyses


def value_fields(text):
    """Locate direct instance properties, retaining the surrounding KiCad file verbatim."""
    from synthesize import TOKEN,token_value
    stack=[]
    symbols=[]
    for match in TOKEN.finditer(text):
        token=match.group()
        if token=="(":
            stack.append([])
        elif token==")":
            fields=stack.pop()
            if len(stack)==2 and stack[-1] and stack[-1][0][0]=="symbol" and fields and fields[0][0]=="property":
                stack[-1].append(("field",fields))
            if len(stack)==1 and fields and fields[0][0]=="symbol":
                props={token_value(val[1][0]):val[2] for tag,val in fields if tag=="field" and len(val)>2}
                if "Reference" in props and "Value" in props:
                    symbols.append((token_value(props["Reference"][0]),props["Value"]))
        elif len(stack)<=3 and stack:
            stack[-1].append((token,match.span()))
    return symbols


def changed_value(text,ref,new):
    matches=[field for name,field in value_fields(text) if name==ref]
    if len(matches)!=1:raise ValueError(f"{ref} must identify one root-sheet symbol instance")
    _,(start,end)=matches[0]
    return text[:start]+json.dumps(new,ensure_ascii=False)+text[end:]


def run_schematic(source,config,output,cli,live,report):
    from boardlab import check,snapshot,save
    report["stage"]="schematic"
    original=output/"input"
    snapshot(source.parent,original,output)
    baseline=output/"baseline"
    shutil.copytree(original,baseline)
    spec=config.get("schematic",{})
    if not isinstance(spec,dict) or set(spec)-{"values","locked"}:
        raise ValueError("Use schematic.values and schematic.locked for schematic optimization")
    values=spec.get("values",{})
    locked=spec.get("locked",[])
    if not isinstance(values,dict) or not isinstance(locked,list) or not all(isinstance(r,str) for r in locked):
        raise ValueError("Invalid schematic values or locks")
    fields=value_fields(source.read_text(encoding="utf-8-sig"))
    names=[name for name,_ in fields]
    for ref in locked:
        if ref not in names:raise ValueError(f"Unknown locked schematic reference {ref}")
    for ref,choices in values.items():
        if not re.fullmatch(r"[RCL]\d+",ref) or names.count(ref)!=1 or ref in locked:
            raise ValueError(f"{ref} must be a unique unlocked root-sheet R, C or L")
        if not isinstance(choices,list) or not choices or any(not isinstance(v,str) or
                not re.fullmatch(r"(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+|[a-zA-ZµΩ]+)?",v) for v in choices):
            raise ValueError(f"Specify numeric component values and optional unit suffixes for {ref}")
    full=config.get("analyses",{})
    allowed={"spice","pdn","xyce","ltspice","timeout_s","kicad_python","kicad_cli"}
    cfg={k:v for k,v in full.items() if k in allowed}
    cfg["kicad_cli"]=str(cli)
    cfg.setdefault("spice",False)
    limits=cfg.get("spice",{}).get("limits",{}) if isinstance(cfg["spice"],dict) else {}
    if values and (not limits or cfg["spice"].get("netlist")):
        raise ValueError("Schematic value optimization requires spice.limits on the exported schematic")
    limit,board_goals=settings(config.get("optimizer",{}))
    requested=set(config.get("required",[]))
    active={n for n in ("spice","pdn","xyce","ltspice") if n in requested or isinstance(cfg.get(n),dict)}
    unknown=requested-(BOARD_CHECKS|{"layout","spice","pdn","xyce","ltspice","erc"})
    if unknown:raise ValueError("Unknown schematic-stage requirements: "+", ".join(sorted(unknown)))
    report["required_analyses"]=sorted(active|{"erc"})
    report["deferred"]=sorted({"PCB DRC and schematic parity",*(requested-active-{"erc"}),
                    *(k for k in full if k in BOARD_CHECKS or k in LAYOUT_SETTINGS),*board_goals})
    def assess(folder,parent=None,action=None):
        sch=folder/source.name
        label=folder.name
        live.capture(sch,label+" · schematic")
        erc=check(cli,sch,folder/"erc.json",True)
        local=dict(cfg)
        for key in ("spice","xyce"):
            if isinstance(local.get(key),dict) and local[key].get("netlist"):
                local[key]={**local[key],"netlist":str((folder/local[key]["netlist"]).resolve())}
        analyses=run_analyses(None,sch,folder/"analysis",local,on_progress=lambda t,d:live.emit(label+" · "+t,detail=d))
        if isinstance(local.get("ltspice"),dict):
            from ltspice_suite import run_ltspice
            opts=dict(local["ltspice"])
            if opts.get("model_dir"):opts["model_dir"]=str((folder/opts["model_dir"]).resolve())
            analyses.append(run_ltspice(sch,folder/"analysis",{"kicad_cli":str(cli),**opts}))
        for path in sorted((folder/"analysis").glob("*-curves.json")):
            live.emit(label+" · "+path.stem,data=json.loads(path.read_text(encoding="utf-8")))
        spice=next((a for a in analyses if a["name"]=="spice"),{})
        distance=0.
        missing=0
        for node,bounds in limits.items():
            vector=spice.get("vectors",{}).get(node.lower())
            if vector is None:
                missing+=1
                continue
            distance+=sum(max(0,(target-vector[key])*(1 if key=="min" else -1))/(abs(target) or 1)
                          for key,target in bounds.items() if key in ("min","max"))
        unmet=sorted(active-{a["name"] for a in analyses if a["status"]=="pass"})
        rank=(erc["errors"],erc["warnings"],len(unmet),missing,round(distance,12))
        result=dict(label=label,schematic=sch.relative_to(output).as_posix(),erc=erc,analyses=analyses,unmet=unmet,
                    parent=parent,action=action,rank=rank,limit_distance=distance)
        report["candidates"].append(result)
        return result
    best=assess(baseline)
    iterations=[]
    tried=set()
    reason="analysis_only"
    while report["mode"]=="optimize":
        if not any(best["rank"]):reason="targets_met"; break
        if len(iterations)>=limit:reason="iteration_limit"; break
        text=(output/best["schematic"]).read_text(encoding="utf-8-sig")
        present={name:json.loads(token) for name,(token,_) in value_fields(text)}
        action=next(((r,v) for r,opts in values.items() for v in opts if present[r]!=v and
                     (best["label"],r,v) not in tried),None)
        if not action:reason="neighborhood_exhausted"; break
        r,v=action
        tried.add((best["label"],r,v))
        folder=output/f"candidate-{len(iterations)+1}"
        shutil.copytree(original,folder)
        (folder/source.name).write_text(changed_value(text,r,v),encoding="utf-8")
        candidate=assess(folder,best["label"],{"ref":r,"value":v})
        improve=candidate["rank"]<best["rank"] and set(candidate["unmet"])<=set(best["unmet"])
        iterations.append(dict(iteration=len(iterations)+1,parent=best["label"],candidate=folder.name,
                               action=candidate["action"],retained=improve,unmet=candidate["unmet"]))
        if improve:best=candidate
        save(output/"iterations.json",iterations)
    report.update(erc=best["erc"],selected=best["schematic"],status="stage_passed" if not any(best["rank"]) else "needs_review",
                  optimization=dict(stop_reason=reason,iterations=iterations,max_iterations=limit,goals={}))
    live.emit("Completed · "+report["status"],detail=report["selected"])
