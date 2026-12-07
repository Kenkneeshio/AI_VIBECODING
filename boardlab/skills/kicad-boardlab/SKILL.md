---
name: kicad-boardlab
description: Analyze and optimize KiCad and Altium Designer projects with BoardLab. Use for iterative routing, signal and power integrity, thermal and ground design, DFM, DFT, and verified native Altium write-back.
---

# KiCad BoardLab

Locate BoardLab from the current checkout or read the KiCad 9 plugin's `suite-root.txt` in the user's Documents folder under `KiCad/9.0/scripting/plugins/boardlab_suite`. Run the checkout's `Run-BoardLab.ps1` with the saved design and its profile. The launcher selects KiCad's Python. Inspect the actual schematic, board stackup, pads, nets, active KiCad rules and existing `boardlab.json` before choosing moves or measurements.

Choose the stage that matches the task.

For Altium, start with the saved `.PrjPcb` to include its board and schematic. A single `.PcbDoc` or `.SchDoc` runs independently. Read `examples/altium/BoardLab.md` in the checkout. Keep native sources intact. Run an initial import and review its diagnostic inventory, saved pours, stackup, rule mapping, footprint associations and pin connectivity before interpreting electrical limits. To export, set `altium.write_back` in an optimization profile, or apply separately selected KiCad edits with `Write-BoardLabAltium.ps1`. Report the native output path, verified edits, original design findings and outstanding Altium Designer checks separately.

- **Schematic.** A native `.kicad_sch` can be optimized before a PCB exists. Specify a source and models, `analyses.spice.limits`, and allowed root-sheet passive changes in `schematic.values`. Preserve fixed parts in `schematic.locked`. See `examples/schematic-search`.
- **Placement.** Use `-Stage placement`. Identify fixed connectors, holes, datum points and mechanically restricted parts. Specify movable references and allowed positions or absolute windows/rotations under `placement`. Keep native KiCad locks. Use `max_pin_span_mm` as an unrouted placement objective when appropriate. Run thermal, coupling and return-path checks on actual routed geometry before drawing electrical conclusions.
- **Routing or a saved layout.** Use `-Stage routing`. Start from the user's current copper. Provide only applicable loads, aggressor/victim nets, reference planes, grounds, ambient conditions and limits. Use allowed widths, differential/coupled gaps, via-array alternatives, or routing variants to let BoardLab explore physical changes. Set a net's required shape in its base routing policy when its geometry is a requirement. Explicit geometry options include rounded bends, angled doglegs, waypoints and stepped tapers.
- **Assembly, fabrication and test.** Use `analyses.dfm`, `analyses.dft` and `analyses.via_design` with the fabricator's process and the test fixture's actual requirements. Inspect both ends of susceptible passives, thermal connections, plated hole sizes, return and heat vias, and probe accessibility for required nets. The example thresholds in `examples/manufacturing` illustrate the schema. Record assumptions when a process or fixture is unspecified.
- **Release checks.** Use `-Stage verification` with the matching native schematic and board. Set `"mode":"analyze"` and remove the top-level `variants` key to verify the saved copper. Carry forward the intended ERC, DRC/parity, electrical, thermal, manufacturing and test targets.

Put numerical acceptance targets in the profile and design freedom in the search settings. For example, `optimizer.goals.max_rise_c` is a threshold, while `optimizer.width_steps_mm` lists dimensions worth trying. Run the profile in an exclusive output directory. Open `report.json` to inspect the selected artifact, hard-check statuses, measured goals, parent candidates, iterations and stop reason. Use `viewer.html` for geometry snapshots and waveforms.

Open `examples/optimization/README.md` under the BoardLab checkout for working profiles. Ground checks distinguish ground-plane voltage drop under a known load, specified chassis or shield return loops, and coupling between signal traces. For a via comparison, compare the actual filled copper and converged voltage samples on each candidate. For controlled impedance, use the fabricator's stackup and check both field-solver resolutions. On this machine CUDA is available for the PDN sweep. Native DRC, ngspice, atlc and the validated KiPI configuration run on CPU.

For example, run this from PowerShell with the installed plugin and the example manufacturing board. Omit `-Out` to create a fresh run directory automatically.

```powershell
$plugin = Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'KiCad/9.0/scripting/plugins/boardlab_suite'
$suiteRoot = (Get-Content -LiteralPath (Join-Path $plugin 'suite-root.txt') -Raw).Trim()
$board = Join-Path $suiteRoot 'examples/manufacturing/assembly.kicad_pcb'
& (Join-Path $suiteRoot 'Run-BoardLab.ps1') $board -Stage routing -View
```

If a target remains unmet, locate the limiting net, component, physical access point or fixture condition. Try another permitted geometry or component choice supported by that evidence and remeasure. Preserve the original design and passing required checks. An exhausted neighborhood or iteration limit describes the explored choices. Report residual findings, unavailable models and stage-deferred checks explicitly. Present the selected native files, before/after measurements, check reports and replay.
