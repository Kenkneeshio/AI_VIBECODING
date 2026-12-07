"""Collect upstream source snapshots without running downloaded code."""
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import zipfile
import requests

ROOT = Path(__file__).resolve().parent
REPOS = """
KiCad/kicad-source-mirror LibrePCB/LibrePCB horizon-eda/horizon lepton-eda/lepton-eda
freerouting/freerouting krosa-laboratory/kicad-electrothermal-sim antmicro/gerber2ems
thliebig/openEMS thliebig/CSXCAD scikit-rf/scikit-rf sandialabs/xyce ra3xdh/qucs_s
ngspice/ngspice StefanSchippers/xschem ediloren/FastHenry2 ediloren/FasterCap
awslabs/palace RTimothyEdwards/magic KLayout/klayout RTimothyEdwards/netgen
YosysHQ/yosys The-OpenROAD-Project/OpenROAD The-OpenROAD-Project/OpenSTA
efabless/openlane2 verilator/verilator steveicarus/iverilog ghdl/ghdl cocotb/cocotb
gtkwave/gtkwave YosysHQ/sby YosysHQ/nextpnr verilog-to-routing/vtr-verilog-to-routing
google/skywater-pdk google/gf180mcu-pdk IHP-GmbH/IHP-Open-PDK gerbv/gerbv INTI-CMNB/KiBot
""".split()

def fetch(repo):
    dest = ROOT / "downloads" / (repo.replace("/", "--") + ".zip")
    record = ROOT / "evidence" / (dest.stem + ".json")
    if dest.exists() and record.exists():
        return
    url = f"https://codeload.github.com/{repo}/zip/HEAD"
    entry = {"project": repo, "url": url}
    try:
        digest = hashlib.sha256()
        with requests.get(url, stream=True, timeout=(20, 90)) as response:
            response.raise_for_status()
            with dest.with_suffix(".part").open("wb") as f:
                for block in response.iter_content(1024*1024):
                    f.write(block)
                    digest.update(block)
        with zipfile.ZipFile(dest.with_suffix(".part")) as archive:
            files = archive.namelist()
            entry.update(commit=archive.comment.decode(errors="replace"), members=len(files))
            docs = [n for n in files if n.count("/")==1 and Path(n).name.lower().startswith(("readme","license","copying"))]
            evidence = ROOT / "evidence" / dest.stem
            evidence.mkdir(exist_ok=True)
            for name in docs:
                if not name.endswith("/") and archive.getinfo(name).file_size < 2000000:
                    (evidence / Path(name).name).write_bytes(archive.read(name))
        os.replace(dest.with_suffix(".part"),dest)
        entry.update(status="downloaded source",sha256=digest.hexdigest(),bytes=dest.stat().st_size)
    except Exception as exc:
        entry.update(status="download failed",error=str(exc))
    record.write_text(json.dumps(entry,indent=2),encoding="utf-8")
    print(repo,entry["status"],flush=True)

if __name__=="__main__":
    with concurrent.futures.ThreadPoolExecutor(6) as pool:
        list(pool.map(fetch,REPOS))
