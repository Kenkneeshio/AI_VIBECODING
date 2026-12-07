# BoardLab for KiCad and Altium

BoardLab creates a KiCad project from a circuit recipe or optimizes an existing schematic, placement or layout. It tests edits on private copies, measures each revision and saves the selected design, verification report and visual replay. It can also import Altium Designer documents and write supported changes back to a new native project. [Altium workflow and write-back limits](examples/altium/BoardLab.md)

## Quick start on Windows

Install KiCad 9 with its bundled Python and standard libraries. The integration was tested with KiCad 9.0.7. From the repository’s `boardlab` directory, run the CH340G example in PowerShell. This profile needs only KiCad and the Altium readers included here.

~~~powershell
.\Run-BoardLab.ps1 examples/altium/ch340g/USB_Serial_CH340G.PrjPcb -Config examples/altium/ch340g-width.json -Out runs/ch340g -View
~~~

The example tries a wider LED trace under a specified 5 mA load. Open `runs/ch340g/report.md` for the comparison, `viewer.html` in the same directory for the replay, and `altium-output/` for the new native project. Expect exit code 2 and `needs_review` because the source design has existing rule violations. Use a new `-Out` directory for another run, or omit it for an automatically named one. For a nondefault KiCad installation, pass the path to its Python executable with `-KiCadPython`.

To install the PCB Editor plugin and Codex skill, run `.\Install-BoardLab.ps1 -InstallSkill`. Save the board in PCB Editor, then choose **Tools → External Plugins → BoardLab · Route, simulate and compare**. An open editor can refresh its plugins from the same menu. The action reads the saved board and its sibling profile, then opens the viewer.

To uninstall, close PCB Editor and move the installed `boardlab_suite` folder out of KiCad’s scripting plugins directory. The installer prints the exact path. If you installed the Codex skill, move `kicad-boardlab` out of your Codex skills directory as well. To roll back, run the installer from the checkout of the version you want, then reopen PCB Editor.

## Run a KiCad design

The following examples use the solvers requested by their profiles. Configure those runtimes before running the corresponding analyses.

~~~powershell
.\Run-BoardLab.ps1 examples/voltage-divider.json -Config examples/divider-checks.json -View
.\Run-BoardLab.ps1 examples/demo/demo.kicad_pcb -View
.\Run-BoardLab.ps1 examples/precompliance/characterization.kicad_pcb -View
.\Run-BoardLab.ps1 examples/interference/interference.kicad_pcb -View
~~~

The first command creates the symbols, footprint placement, nets, outline, schematic and PCB from the recipe. The second uses an existing project. BoardLab looks for a sibling `boardlab.json` or accepts `-Config <file>`. Each run gets its own directory. With `-Out`, specify a new directory. The selected candidate keeps the project basename and its schematic, board rules and project settings together. Read `report.md` or consume `report.json`. The process exits 0 on a passed run and 2 when the board needs review or a stage fails.

Board-only and placement runs list deferred schematic checks in the report.

## Give this to Codex

> Use BoardLab in this project folder to create a KiCad schematic and routed PCB for [circuit]. The supply is [voltage and tolerance], loads are [currents], connector pinout is [pinout], and the available board area is [dimensions]. Use [fabricator stackup and fabrication rules]. My pass criteria are [voltages, timing or bandwidth, maximum drop, and other limits]. Check component pin numbers and footprint orientation against the exact parts. Create the circuit recipe and analysis profile, then run Run-BoardLab.ps1 with the live viewer. Compare straight and curved candidates where electrically appropriate. Deliver the chosen KiCad project, simulation results, rule-check reports, and replay. Record any missing model or unsupported acceptance test as an unmet requirement.

Start with [the divider recipe](examples/voltage-divider.json), [its voltage acceptance window](examples/divider-checks.json), and [the filter's simulation profile](examples/demo/boardlab.json). The recipe generator supports its declared symbol, pin and placement fields. Complex multi-unit symbols, hierarchical design, packages requiring custom pin mapping, and project-specific design constraints may require native schematic authoring. BoardLab can also start directly from that native project.

## Routing and acceptance

The native router searches candidate connections and evaluates them with KiCad DRC. Configure per-net `width_mm`, `min_length_mm`, and `max_length_mm` under `routing.nets`. For a two-pad net, add `neckdown_width_mm` and `neckdown_length_mm` to keep a short, narrow escape at each terminal and a wider trunk. The verifier follows the copper path from the pads to check transition distances. Candidate overrides can vary `fillet_radius_mm`, `detour_mm`, and `optimize_existing`. The optional `freerouting` backend exports Specctra DSN, runs a local Java router, and imports the SES result. Its configuration is separate from native routing options. To use it, set a candidate's `backend` to `freerouting` and provide a usable JAR and Java runtime or use the provisioned local copies.

Set `-Stage schematic`, `placement`, `routing`, or `verification` to start where you are in the design. A schematic can be optimized on its own. On a partially routed placement, BoardLab can measure existing copper, preserve fixed parts and record unfinished routes. Full verification requires the matching schematic. The CLI accepts native schematic, board and project files. [Stage examples and optimizer settings](examples/optimization/README.md)

The optimizer measures the original first. It compares explicit routing variants, then takes an eligible edit from the best retained candidate. It rechecks native rules, connections, parity, geometry policies and required analyses. Physical violations and failed checks take priority over numerical goals. Previously passing required analyses must continue to pass for a new candidate to win. On ties it compares additional measures including DC drop, via count and copper length. Each accepted or rejected edit, parent, measured objective and stopping reason appears in the report. A pass covers the declared model and limits. An early-stage pass lists the deferred work. Exhausting an iteration budget or the allowed edits leaves unmet targets visible.

## Simulation

| Profile field | Operation |
|---|---|
| `analyses.spice` | Export the schematic to SPICE and evaluate it with ngspice. Supply device models, stimulus, ground and analysis directives. Set vector limits to verify circuit behavior. |
| `analyses.ltspice` | Independently run the schematic or supported deck in local LTspice and check vector limits. Its model dialect and supported analyses differ from ngspice. |
| `analyses.xyce` | Execute the schematic-exported deck with Xyce and evaluate named `.PRINT` columns against limits. |
| `analyses.gerber2ems` | Export the candidate's actual copper and drills, apply supplied simulation ports and stackup, solve with openEMS and inspect convergence and S-parameter limits. |
| `analyses.impedance` | Use atlc to measure a uniform top-layer microstrip or differential pair. Sweep allowed widths and pair edge gaps, edit the candidate, reload it, and verify the field solution and KiCad DRC. |
| `analyses.emi` | Predict isolated conducted harmonics through an ngspice LISN fixture. Estimate radiated fields with a trace-and-image-current model or solve the finite board geometry in openEMS with a near-field to far-field transform. Supply RMS source amplitudes, receiver distance and limits. |
| `analyses.immunity` | Inject a sinusoidal Thévenin source into a named pad of the schematic through a specified fixture. Sweep frequency with ngspice and test a monitored node against its RMS voltage limit. |
| `analyses.thermal` | Use KiPI to solve current and steady-state heat flow on actual copper. Report the hotspot, voltage drop and a current bracket at the requested temperature rise. |
| `analyses.ground_loop` | Find independent cycles in a declared board, chassis and shield return network. Check the board contacts, solve circulating branch currents with ngspice, and compare optional differential reference voltages with their limits. |
| `analyses.ground_noise` | Inject DC between two board contacts and sense the signed voltage between two other contacts on the same ground net using KiPI. Apply an explicitly specified transfer inductance with ngspice for harmonic ground-bounce estimates. |
| `analyses.crosstalk` | Extract even and odd modes with atlc. Use ngspice to drive one routed trace and measure near-end and far-end transient coupling into a separately terminated victim trace. |
| `analyses.via_design` | Apply and verify solid or thermal-relief pad connections to filled planes. Count thermal, ground stitching and signal-transition vias with native layer, drill, diameter and copper-contact checks. |
| `analyses.dfm` | Apply fabrication minimums with native DRC. Screen selected two-terminal SMT parts for unequal pad, paste and nearby copper areas. Authorized escape edits can rebalance the connection. |
| `analyses.dft` | Check specified nets for electrically connected, accessible probe copper on the required side, with fixture pitch and clearance. Authorized edits can add board-only test lands. |
| `max_length_mm`, `max_resistance_ohm`, `matched_groups` under `analyses` | Check routed lengths, nominal planar two-terminal copper resistance, and eligible path-length groups. |
| `analyses.trace_dc` | Solve a copper trace network with named source and load pads. The model requires connected trace endpoints and suitable via/stackup inputs. |
| `analyses.kipi_dc` | Mesh actual board copper and solve DC power delivery for specified VRMs and loads. Inspect terminal voltage drops, energy balance and stackup assumptions. |
| `analyses.pdn` | Sweep a user-supplied lumped RLC rail model. Run capacitor corners on CPU or CUDA. This model is independent of the extracted board geometry. |

For an RTX 3090 PDN sweep, pass `-GpuPython` with the path to a Python environment containing CUDA-enabled PyTorch. The installer accepts the same argument to save it for later runs. The PDN profile can request `backend: cuda` explicitly. KiCad DRC, the native router and ngspice use CPU execution. The `required` array names the results needed for acceptance. Unsupported mandatory names prevent a successful run.

The [characterization project](examples/precompliance/README.md) runs impedance tuning, emissions, RF susceptibility and current capacity on one KiCad board. Its [profile](examples/precompliance/boardlab.json) specifies every load, harmonic and acceptance limit. These checks run on the CPU. The heat map, current sweep, RF curves and saved layouts appear in the interactive timeline.

For a saved board that you want to inspect as routed, set `"mode": "analyze"` and omit `variants`. BoardLab snapshots the design, runs ERC, DRC and the requested simulations, and reports the result for that layout. The [ground and crosstalk project](examples/interference/README.md) uses this mode. The [split-ground profile](examples/split-ground/boardlab.json) measures the simulated voltage across a real AGND-to-DGND jumper under a specified external drive.

## Live view and time lapse

Open the run's `viewer.html` in a browser. **Follow live** tracks new schematic, layout, routing and solver events. Turn it off to scrub; **Play time lapse** replays events at the chosen presentation speed. Images are native KiCad SVG exports. Charts use solver samples. A solver that reports only stage completion contributes a completed result. The viewer does not fabricate intermediate geometry or solver samples. The browser can reopen the saved timeline offline.

The batch worker writes its native diagnostics to `worker.log`. A KiCad wx assertion terminates that worker and records the source file, function, line and condition. Inspect an individual routing attempt in `candidate-N/router.log`. The CLI and plugin preserve the worker exit status in failure reports.

To capture independent KiCad edits, use the bundled Python with `watch_design.py <project.kicad_pro> --out <new-folder> --view`. It records saved design states. An optional MP4 export uses host Python, Playwright, an installed Chromium browser, and FFmpeg:

~~~powershell
python render_replay.py runs/from-prompt --browser "C:\Program Files\Google\Chrome\Application\chrome.exe" --out runs/from-prompt/time-lapse.mp4
~~~

## Solver setup

The setup guide lists the executables, environment variables and profile options for each analysis. The research inventory includes upstream sources and artifact hashes. [Solver setup and tool collection](tool-data/INDEX.md)

Install external solvers for the analyses you enable. For controlled impedance, set `BOARDLAB_ATLC` to the atlc executable or put `atlc` on `PATH`. For thermal analysis, set `BOARDLAB_KIPI_SOURCE` to the KiPI source directory and `BOARDLAB_KIPI_PYTHON` to the Python executable for its environment. See the [impedance example](examples/impedance/README.md) and [thermal fixture](examples/thermal/README.md) for their stackup, material and excitation settings.

## Run the tests

From the `boardlab` directory, use the KiCad Python interpreter. The first command exercises the Altium integration with KiCad alone. The second runs the full regression suite and also requires atlc, the ngspice command-line program and the KiPI environment described above.

~~~powershell
& 'C:/Program Files/KiCad/9.0/bin/python.exe' -m unittest discover -s tests -p 'test_altium*.py' -v
& 'C:/Program Files/KiCad/9.0/bin/python.exe' -m unittest discover -s tests -v
~~~
