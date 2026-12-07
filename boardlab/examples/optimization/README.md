# Optimize a design at its current stage

Run these examples from the BoardLab checkout with PowerShell. Each command creates a fresh output directory. Add `-View` for live playback.

| Stage or measurement | Command |
|---|---|
| Schematic-only voltage tuning, with R1 locked | `.\Run-BoardLab.ps1 examples/schematic-search/divider.kicad_sch` |
| Placement before route completion | `.\Run-BoardLab.ps1 examples/precompliance/characterization.kicad_pcb -Config examples/optimization/placement.json` |
| Placement with rerouting of affected nets | `.\Run-BoardLab.ps1 examples/precompliance/characterization.kicad_pcb -Config examples/optimization/routed-placement.json` |
| Rounded TX with angled entries and a variable-width taper | `.\Run-BoardLab.ps1 examples/precompliance/characterization.kicad_pcb -Config examples/optimization/custom-routing.json` |
| Measured crosstalk and trace heating | `.\Run-BoardLab.ps1 examples/interference/interference.kicad_pcb -Config examples/optimization/thermal-coupling.json` |
| Counted thermal, stitching and signal-transition vias | `.\Run-BoardLab.ps1 examples/via-design/coupon.kicad_pcb -Config examples/optimization/plane-vias.json` |
| Four-terminal ground shift under a 1 A load | `.\Run-BoardLab.ps1 examples/ground-via-optimization/ground-vias.kicad_pcb -Config examples/optimization/ground-vias.json` |
| Assembly balance and physical probe access | `.\Run-BoardLab.ps1 examples/manufacturing/assembly.kicad_pcb` |

Set `optimizer.max_iterations` to bound the number of attempted edits. Specify acceptable limits in `optimizer.goals`. A board can target temperature rise, DC drop, near/far-end crosstalk, sampled ground noise, DC ground shift, circulating current, emissions margin, via count, copper length or placement pin span. An unavailable measurement cannot pass its target. Pin span is the sum of the net bounding boxes' half perimeters and can be measured before routing.

Set `optimizer.width_steps_mm` by net and `optimizer.pair_gaps_mm` for the two specified coupled lines. Candidate via variants configure actual sites on the board. The return-loop profile can bind board copper branches to the KiPI driving-point resistance extracted for the same revision. The chassis connections, source and harmonic conditions still need explicit models. The thermal solver models steady-state copper heating and the assembly balance screen estimates geometric risk.

Use `placement.locked` and KiCad footprint locks for mechanical restrictions. Declare movements under `placement.movable` with discrete positions or a bounded window, a step, and allowed rotations. The optimizer compares the saved placement and permitted alternatives. In routing, a placement change can reopen the attached copper and trigger local rerouting. See the [routing styles example](../routing-styles/README.md) for true circular fillets, angle selection, waypoints and stepped trace widths.

For an as-built verification, use `"mode": "analyze"`, remove `variants`, supply the matching schematic and specify `-Stage verification`. Read `report.md` for the selected project, residual issues and deferred checks. Inspect `report.json` and `iterations.json` for full candidate data. The viewer replays the saved revisions and sampled solver outputs.

## Verified examples

| Example | Outcome |
|---|---|
| [Schematic only](../schematic-search/boardlab.json) | ngspice measured 1.10 V after R2 changed to 5 kΩ. R1 stayed at 10 kΩ. |
| Unrouted divider placement | Reported four unfinished connections, zero physical DRC errors and a deferred thermal target until VIN has copper. |
| [Thermal and crosstalk search](thermal-coupling.json) | Changing the rail width and signal gap reduced predicted rise at 1 A from 1.94 to 1.35 °C and far-end crosstalk from 26.17 to 11.92 mV. |
| [Ground via search](../ground-via-optimization/verification/optimizer-summary.json) | Five ground stitching vias and nine thermal vias brought the worst two-mesh voltage difference to 0.00505 mV at 1 A. |
| [Fabrication and test access](../manufacturing/boardlab.json) | R1's nearby copper area balanced, both ground nets gained accessible 1.5 mm test lands, and the two explicit router profiles reported zero opens. |
| [Impedance and pre-compliance](../precompliance/README.md) | atlc calculated 49.39 Ω single-ended and 99.97 Ω differential on the selected copper. The report also covers emissions, immunity and temperature rise under the stated fixture. |
| Iteration limit | A deliberately unreachable placement goal returned `needs_review` and retained the best evaluated board. |
