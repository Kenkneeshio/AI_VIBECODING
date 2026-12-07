# Ground returns and crosstalk

This routed KiCad board has four plated probe contacts on a continuous bottom ground plane and two parallel top traces with separate terminals. The saved traces are 0.30 mm wide with 0.28 mm edge clearance. The names DP and DN come from the impedance coupon. For this experiment the source drives only DP and both ends of DN have quiet 50 Ω terminations.

```powershell
.\Run-BoardLab.ps1 examples/interference/interference.kicad_pcb -View
.\Run-BoardLab.ps1 examples/split-ground/split-ground.kicad_pcb -View
```

| Question | Model and inputs |
|---|---|
| Does an external ground loop carry current? | K1 and K2 connect through the board and through a specified pair of fixture bonds via a chassis contact. The PCB branch uses the independently extracted two-terminal copper resistance. The two external bonds, their inductance and the 10 mV RMS drive at 60 Hz are bench assumptions. The cycles and branch currents appear in the report. |
| Can two points on GND have different voltages? | Apply 1 A from K1 to K2. Sense K3 minus K4. KiPI solves the DC distribution on two meshes and reports the signed transfer resistance separately from the driving-point resistance. The AC example adds an illustrative 0.5 nH transfer inductance. |
| What voltage reaches the quiet trace? | Drive J1.1 with a 1 V step and a 100 ps linear rise. atlc solves both modes for the uniform coupled length. ngspice simulates the transient at both ends of the victim. Compare peak absolute voltage with the configured limits using the reported mesh sensitivity. |
| What happens between separate analog and digital grounds? | In the split-ground project, R1 physically links the AGND and DGND pads. A modeled external equipment connection creates a second return. The probe results distinguish the voltage across the link from the voltage between more distant contacts. |

Physical copper and real component pads come from the boards. Fixture impedances, cable or shield connections, source spectra and edge rates come from the profiles. Unspecified external connections, distributed chassis currents, via-to-via crosstalk and arbitrary multi-aggressor coupling require additional models.

For a structural inventory on an existing design, use `"ground_loop": {"mode":"inventory","reference_nets":["AGND","DGND"]}` under `analyses`. BoardLab inspects fitted 0 Ω links and KiCad net ties between the named references. A detected cycle requires a driven return model to quantify its current. In the split-ground example the board has one fitted link, and attaching the modeled equipment creates the closed loop.

Inspect the [combined profile](boardlab.json), [split-ground profile](../split-ground/boardlab.json), and [ground-noise solver and validation](../ground-noise/README.md).

The first command generates a report with per-tone ground noise and near- and far-end crosstalk. The second reports the board's bond inventory and the driven loop through the external equipment. A separate run with tighter current, noise and crosstalk limits crossed all three on the same PCB.
