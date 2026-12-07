# BoardLab tool collection

BoardLab was tested with the Windows release of KiCad 9.0.7. The launcher uses KiCad’s Python, PCB bindings and CLI. KiCad supplies the ngspice shared library used for schematic simulation. The [quick start](../README.md) runs a native Altium import and trace-width comparison with the KiCad installation alone.

## Optional solver setup

Configure the solvers requested by your design profile. Set environment variables in the shell that starts BoardLab or PCB Editor, or put the relevant executable paths in your profile. Check each analysis status in the generated `report.json`.

| Feature | Runtime and configuration |
| --- | --- |
| Autorouting with Freerouting | Provide the Freerouting JAR with `FREEROUTING_JAR` and Java with `FREEROUTING_JAVA`. The tested Freerouting 2.6.0 uses JRE 25. The BoardLab geometry router also supports straight, rounded and tapered paths. |
| DC power integrity, ground voltage and steady-state thermal | Use a KiPI checkout and a separate Python environment with its standalone dependencies. Set `BOARDLAB_KIPI_SOURCE` to the checkout and `BOARDLAB_KIPI_PYTHON` to that environment’s Python. |
| Trace and differential impedance | Supply an atlc executable on `PATH` or set `BOARDLAB_ATLC`. The Windows helper builds atlc 4.6.1 with Git Bash and MinGW-w64 GCC. [Impedance profile and build helper](../examples/impedance/README.md) |
| Conducted emissions, ground loops and crosstalk | Supply the ngspice command-line executable on `PATH`. For a nonstandard location, the conducted-emissions and ground-loop sections accept `executable`, and the crosstalk and ground-noise sections accept `ngspice`. Crosstalk also uses atlc. [Interference fixture](../examples/interference/README.md) |
| Radiated fields and S-parameters | For the NF2FF profile, supply the `radiated.python` interpreter with the openEMS and CSXCAD Python bindings and set `radiated.openems_dir` to the openEMS binaries. The separate Gerber-to-S-parameter adapter accepts `executable` (gerber2ems), `openems_dir` and `gerbv_dir`. [Emissions example](../examples/emc/README.md) |
| Circuit comparisons | Set `analyses.xyce.executable` to Xyce, or put Xyce on `PATH`. For a licensed LTspice installation, provide its executable via `LTSPICE_EXE`. |
| CUDA power-distribution sweeps | Pass `-GpuPython` to the launcher with a Python executable that has CUDA-enabled PyTorch. The CUDA worker prefers an available RTX 3090. Choose `analyses.pdn.backend` as `cpu`, `cuda` or `auto`. |
| Video export | The browser viewer works directly on each run. MP4 export with `render_replay.py` requires Python Playwright, a Chromium-family browser and FFmpeg on `PATH`. |

For the tested KiPI source, run the following from the BoardLab directory with Git and Python 3.10 available. These commands create files in the default locations used by the integration.

~~~powershell
$ki = Join-Path $PWD 'tool-data/extra/KiPI'
git clone https://github.com/drewsum/KiPI.git "$ki/source/KiPI-HEAD"
git -C "$ki/source/KiPI-HEAD" checkout --detach a8591905ca8cd378ede1202117b2f1e0d36de5bc
py -3.10 -m venv "$ki/env"
& "$ki/env/Scripts/python.exe" -m pip install -r "$ki/source/KiPI-HEAD/requirements-standalone.txt"
~~~

To build the tested Windows atlc from its recorded source archive, run these commands with MinGW-w64 GCC on `PATH`, Git Bash installed, and Python 3.12 available. The helper checks the archive digest before compiling it.

~~~powershell
$archive = Join-Path $env:TEMP 'atlc_4.6.1.orig.tar.bz2'
Invoke-WebRequest https://deb.debian.org/debian/pool/main/a/atlc/atlc_4.6.1.orig.tar.bz2 -OutFile $archive
py -3.12 examples/impedance/build_atlc.py --archive "$archive" --gcc (Get-Command gcc.exe).Source
~~~

## Research inventory

The [artifact inventory](inventory.json) identifies 79 inputs examined with REA and Craft Anything, comprising 51 distributions, 15 executables and 13 vendor documents. It lists file sizes and SHA-256 digests, along with recorded upstream URLs and source revisions when available. The studies below describe the tested interfaces, demonstrated solver results and remaining coverage. References in those historical studies to local runs and runtime directories describe the original measurement environment.

- [PCB editors, routing and manufacturing](pcb-study.md)
- [Circuit, interconnect and electromagnetic solvers](electrical-study.md)
- [IC layout, synthesis, timing, verification, FPGA and PDKs](ic-study.md)
- [Commercial simulation and design tools](vendor-study.md)

The checkout includes self-contained input fixtures and selected verification data for [pre-compliance simulations](../examples/precompliance/README.md), [ground and crosstalk analysis](../examples/interference/README.md), [full-wave emissions](../examples/emc/verification/quiet.json) and [Altium native write-back](altium/evidence/paired-native-audit.json).
