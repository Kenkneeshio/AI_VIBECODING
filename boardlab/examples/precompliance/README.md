# PCB characterization project

Open `characterization.kicad_pro` in KiCad or run the following command from the BoardLab folder.

```powershell
.\Run-BoardLab.ps1 examples/precompliance/characterization.kicad_pcb -View
```

The board is a 40 × 30 mm two-layer test coupon. Its KiCad stackup specifies 35 µm copper on each face and a 0.20 mm dielectric with relative permittivity 4.2. The bottom ground fill connects to physical probe pads. The input deliberately uses 0.18 mm copper for both the TX line and the DP/DN pair. The separate RAIL conductor is 24 mm long and 0.50 mm wide. A 1 kΩ / 1 nF network provides a monitored node for RF injection.

| Check | What the profile requests |
|---|---|
| TX impedance | Tune to 50 Ω within 3 Ω across the supplied trace widths. |
| DP/DN impedance | Tune to 100 Ω differential within 5 Ω across the supplied widths and edge-to-edge gaps. Preserve both pad locations. |
| Conducted emissions | Drive RAIL with isolated RMS currents at 0.15, 1 and 10 MHz. Compare the ngspice receiver voltage with an internal 55 dBµV limit. |
| Radiated emissions | Drive RAIL with 1 mA RMS at 30, 100 and 200 MHz. Compare the estimated field at 3 m with the applicable FCC §15.109(a) spot limits. |
| RF susceptibility | Apply a 1 V RMS open-circuit source through 150 Ω and 1 µF. Sweep 150 kHz to 80 MHz and require SENSE to remain at or below 0.75 V RMS. |
| Current capacity | Apply 1 A between TP3 and TP4, at 25 °C ambient and zero forced airflow. Find the current that raises the hottest point by 20 °C. |

To adapt the project, copy the [profile](boardlab.json) alongside your saved schematic and PCB. Supply the actual manufacturing stackup, define the net and pad names, and replace the example stimuli and thresholds with those of your design. The emissions inputs on this coupon are synthetic. For product screening, their amplitude and frequency must come from a measurement or a circuit model that represents the operating condition of interest.

The impedance result applies to the uniform section over continuous reference copper. Pads, vias, connectors, bends, manufacturing spread and material dispersion need their own characterization. The thermal solver models a continuous DC load under the specified cooling conditions. Connector ratings, component dissipation and transient events can impose a lower limit. [Thermal solver and worked examples](../thermal/README.md)

For a finite-board radiation simulation, use the [openEMS NF2FF settings](../emc/nf2ff.json) as the value of `analyses.emi` on this board. That example evaluates a separate set of 1–2 GHz harmonics against an engineering mask. The saved run records field decay and the change on mesh refinement. [Emissions models and scope](../emc/README.md)

The regulatory masks compare isolated sinusoidal levels at the stated distance or port. Whole-product compliance also depends on the detector, operating modes, enclosure, attached cables and test setup. The RF injection model covers linear differential pin response. Radiated immunity, common-mode cable injection, ESD, EFT and surge require separate tests. [FCC radiated limits](https://www.ecfr.gov/current/title-47/chapter-I/subchapter-A/part-15/subpart-B/section-15.109) · [FCC conducted limits](https://www.ecfr.gov/current/title-47/chapter-I/subchapter-A/part-15/subpart-B/section-15.107)

Run the command above to generate the selected board, impedance readback, emissions margins, thermal map and visual replay. In the grid-refinement test at 1 A, reducing the thermal grid from 0.25 to 0.125 mm changed the predicted peak rise from 1.942 to 1.908 °C. The 20 °C-rise bracket moved from 3.084–3.109 A to 3.111–3.136 A. Both indicate roughly 3.1 A for the modeled rail and cooling conditions.
