# Reducing ground shift by changing via placement

The fixture drives **1 A DC from EP1.1 to TP1.1**. High-impedance Kelvin probes S1.1 on F.Cu and S2.1 on B.Cu sample the voltage difference at the same board coordinates, 4 mm from the driven pad center. The board has two 35 µm ground pours separated by 1.53 mm of laminate. The KiPI model uses copper at 20 °C and a specified via barrel plating thickness of 25 µm. These are design inputs for this coupon.

The optimizer varies the number and spacing of grounded vias and keeps pad, stimulus, layer, thermal relief, manufacturing limits and acceptance thresholds fixed. The default layout uses four under-pad vias and three stitching vias. The dense layout uses nine and five. Both independently reloaded layouts pass native KiCad DRC with zero errors and zero opens. BoardLab checks that every thermal via reaches the B.Cu plane and that every stitching via contacts both planes on the same saved copper islands as TP1.1.

| Physical layout | Coarse Kelvin shift (mV) | Fine Kelvin shift (mV) | Fine source-to-sink resistance (mΩ) |
|---|---:|---:|---:|
| Default | 0.053249 | 0.052822 | 0.266488 |
| Dense | 0.004891 | 0.005047 | 0.223232 |

The objective requires the larger absolute Kelvin shift of the two meshes to be at or below **0.020 mV**. Mesh disagreement must remain below 0.001 mV. The dense layout meets the objective. This comparison measures actual changes to the modeled copper and via barrels. The separate 1 Hz resistive sensitivity check uses an assigned zero transfer inductance. The DC optimization objective uses the finite-element voltage drops. The [two-mesh comparison](verification/physical-comparison.json) includes current-conservation residuals and the SHA-256 of each simulated PCB.

The normal BoardLab pipeline retained two successive candidates and stopped when the dense layout met the configured objective. Baseline, default and dense layouts each recorded zero native DRC errors and zero opens. The [optimization run summary](verification/optimizer-summary.json) identifies their PCB hashes, physical via counts and electrical results.

Run the [optimization profile](../optimization/ground-vias.json) from the BoardLab directory with a fresh output path.

```powershell
& 'C:/Program Files/KiCad/9.0/bin/python.exe' boardlab.py examples/ground-via-optimization/ground-vias.kicad_pcb --config examples/optimization/ground-vias.json --out runs/ground-via-search
```
