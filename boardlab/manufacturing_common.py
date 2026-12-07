"""Shared KiCad project staging and verification for fabrication and probe candidates."""
from collections import Counter
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import worker_process
import tempfile


def positive(value, name):
    value = float(value)
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be finite and positive")
    return value


def executable(hint=None):
    import pcbnew
    exe = hint or shutil.which("kicad-cli")
    if not exe:
        exe = next((p/"kicad-cli.exe" for p in Path(pcbnew.__file__).resolve().parents
                    if (p/"kicad-cli.exe").is_file()), None)
    if not exe:
        raise ValueError("KiCad CLI unavailable")
    return str(exe)


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, allow_nan=False), encoding="utf-8")


def drc(board, path, cli, timeout, parity=False):
    args = [executable(cli), "pcb", "drc", "--format", "json", "--all-track-errors",
            "--severity-warning", "--severity-error"]
    if parity:
        args.append("--schematic-parity")
    p = worker_process.run([*args, "-o", str(path), str(board)], capture_output=True, text=True,
                       errors="replace", timeout=timeout)
    if p.returncode or not path.is_file():
        raise ValueError(f"KiCad DRC failed: {(p.stderr or p.stdout)[-800:]}")
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _signatures(report):
    return Counter((group, v["type"], v["severity"], v.get("description",""),
                    tuple(sorted(i.get("uuid","") for i in v.get("items",[]))))
                   for group in ("violations","unconnected_items","schematic_parity")
                   for v in report[group] if not v.get("excluded",False))


def _repair_profiles(name, cfg):
    yield cfg
    policy = cfg.get("tombstone",{}) if name=="dfm" else cfg
    key = "repair_refs" if name=="dfm" else "repairs"
    choices = policy.get(key,[])
    if len(choices)<2:
        return
    # After a conflicting batch, try leaving out each proposal, then individual proposals.
    # The outer BoardLab optimizer can use a different budget on the next pass.
    seen = set()
    limit = int(cfg.get("max_fix_trials",12))
    if limit<1:
        raise ValueError("max_fix_trials must be positive")
    for group_size in (len(choices)-1,1):
        for i in range(len(choices)):
            indexes = (i,) if group_size==1 else tuple(j for j in range(len(choices)) if j!=i)
            if indexes in seen:
                continue
            if len(seen)+1 >= limit:
                return
            seen.add(indexes)
            changed = {**policy,key:[choices[j] for j in indexes]}
            yield {**cfg,"tombstone":changed} if name=="dfm" else changed


def candidate(name, source, target, out, cfg, cli, analyze, modify):
    """Commit a verified candidate atomically, keeping the original and rejected boards separate."""
    import pcbnew
    from boardlab import snapshot
    from route_board import refill
    source, target = Path(source).resolve(), Path(target).resolve()
    result = {"name":name + "_fix","status":"error","changed":False}
    try:
        if source == target or (target.exists() and os.path.samefile(source,target)):
            raise ValueError("A candidate requires an output board distinct from the source")
        parity = source.with_suffix(".kicad_sch").is_file()
        result["parity"] = "checked" if parity else "deferred: no matching schematic"
        out = Path(out).resolve()
        out.mkdir(parents=True,exist_ok=True)
        folder = Path(tempfile.mkdtemp(prefix=name+"-fix-",dir=out))
        result["artifacts"] = str(folder)
        with tempfile.TemporaryDirectory(prefix="boardlab-assembly-") as tmp:
            project = Path(tmp)/"project"
            snapshot(source.parent, project, out)
            staged = project/source.name
            before = analyze(staged, folder/"before", cfg)
            if before["status"] == "pass":
                return dict(result,status="skipped",detail=f"{name} already passes")
            if before["status"] != "fail":
                raise ValueError(before["detail"])
            baseline = drc(staged,folder/"before-drc.json",cli,120,parity)
            tried = []
            for number,profile in enumerate(_repair_profiles(name,cfg),1):
                shutil.copyfile(source,staged)
                board = pcbnew.LoadBoard(str(staged))
                changes = modify(board,profile,before)
                if not changes:
                    continue
                trial = folder if number==1 else folder/f"trial-{number}"
                trial.mkdir(exist_ok=True)
                refill(board)
                if not pcbnew.SaveBoard(str(staged),board):
                    raise ValueError("KiCad could not save the modified candidate")
                after = analyze(staged,trial/"after",cfg)
                verification = drc(staged,trial/"after-drc.json",cli,120,parity)
                introduced = _signatures(verification) - _signatures(baseline)
                tried.append(dict(trial=number,new_findings=sum(introduced.values()),changes=changes,
                                 check=after["status"],after_findings=after.get("finding_count")))
                if (not introduced and after["status"] in ("pass","fail")
                        and after["finding_count"] < before["finding_count"]):
                    break
            else:
                if not tried:
                    return dict(result,status="skipped",detail="No eligible authorized repair")
                return dict(result,status="fail",detail="Candidate trials failed to improve the check without introducing "
                            "DRC, connectivity or schematic-parity findings",trials=tried)
            target.parent.mkdir(parents=True,exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=target.parent,delete=False) as stream:
                pending = Path(stream.name)
            try:
                shutil.copyfile(staged,pending)
                os.replace(pending,target)
            finally:
                pending.unlink(missing_ok=True)
            return dict(result,status="pass",changed=True,detail=f"{name} findings {before['finding_count']} → {after['finding_count']}",
                        changes=changes, before_findings=before["finding_count"],after_findings=after["finding_count"],
                        output=str(target),new_findings=0,trials=tried)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as exc:
        return dict(result,detail=str(exc))
