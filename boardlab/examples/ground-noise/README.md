# Ground shift between two real pads

Use `fixture.json` under `analyses.ground_noise` on the neighboring `examples/interference/interference.kicad_pcb` board or the included `kelvin.kicad_pcb` foil. KiPI extracts copper polygons, planes, tracks, plating and four distinct pads from the saved board. The fixture injects current into K1.1 and collects it at K2.1. K3.1 and K4.1 act as unloaded equipotential sense contacts. The signed voltage is K3.1 minus K4.1. K2.1 defines the potential datum. The calculation uses the saved copper thickness and copper resistivity at 20 °C.

KiPI solves two meshes with maximum edges of 0.70 and 0.35 mm. Both meshes must pass the DC limit, their sense-voltage difference must satisfy the mesh tolerance, and the terminal currents must balance. The report includes the injection-to-sink resistance for return-loop modeling and the independent four-terminal transfer resistance for the noise calculation.

The ngspice fixture calculates the complex transfer impedance at each specified sinusoidal current component. It uses the extracted DC transfer resistance and a separately supplied, signed transfer inductance. The example assigns 0.5 nH to demonstrate sensitivity. A measured result or a validated electromagnetic model must establish this input and its usable bandwidth on a design. Each tone has an RMS current and its own RMS voltage limit. Outputs include millivolts, dBµV, complex impedance and margin on both meshes. Negative DC transfer and inductive polarity are supported. The model covers one ground net and one specified current path. Physical bonds between different nets require a separate model.

## Verification

The **Kelvin foil** has a 2.0 mm wide, 35 µm thick straight conductor with 17.8 mm of copper between the equipotential sense-contact edges. Its analytic transfer resistance at 20 °C is 4.383886 mΩ. The two finite-element solutions reproduce this to within 0.000001 mΩ. Swapping the sense leads reverses the extracted voltage while preserving its magnitude. The native PCB passes KiCad DRC with zero violations and zero opens.

The **interference board** has a finite B.Cu reference plane with separate current and voltage contacts. A 1 A DC current produces a 0.509318 mV sense shift. The current-pad resistance is 1.238299 mΩ. With the assigned 0.5 nH transfer inductance, 100 mA RMS at 30 MHz gives 9.42492 mV RMS. A 6 mV DC limit and a 12 mV AC limit pass. Tightening those limits to 0.40 mV and 8.0 mV causes both checks to fail. Both numerical outcomes apply only to the supplied excitation and modeled return path.

The [passing result](verification/interference-pass.json), [over-limit result](verification/interference-over.json) and [ngspice deck](verification/interference.cir) are retained. To repeat the analytic and limit-crossing tests from the BoardLab directory, run the following command.

```powershell
& 'C:/Program Files/KiCad/9.0/bin/python.exe' -m unittest discover -s tests -p 'test_ground_noise.py' -v
```
