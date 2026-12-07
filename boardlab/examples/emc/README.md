# Conducted and radiated emissions screening

`precheck.json` and `nf2ff.json` are configurations for `analyses.emi` on the adjacent `precompliance/characterization.kicad_pcb` board. The fixture drives TP3.1 and terminates TP4.1 on RAIL. Its actual routed path is 24 mm long and 0.50 mm wide. The model uses the supplied 0.20 mm separation to the saved B.Cu GND fill. Each example supplies synthetic continuous-wave current harmonics and project-specific spot limits.

The saved characterization stackup specifies a 0.20 mm core, relative permittivity 4.2, loss tangent 0.018 and 35 µm copper. The engine reads the saved physical stackup and checks any supplied `path.height_mm`, `path.epsilon_r`, `path.copper_um` and full-wave `radiated.loss_tangent` values against it. You can omit these values when they appear on the board. For a board without a saved stackup, specify all three path properties and identify their source in `path.bench_stackup_source`. Full-wave analysis also requires a dielectric loss tangent.

From the BoardLab folder, run either emission profile with the KiCad Python interpreter. Choose a new output directory for each run.

```powershell
& 'C:/Program Files/KiCad/9.0/bin/python.exe' -c "import sys,json; from pathlib import Path; from emi_suite import run_emi; result=run_emi('examples/precompliance/characterization.kicad_pcb',None,sys.argv[2],json.loads(Path(sys.argv[1]).read_text()),on_progress=lambda title,msg: print(msg,flush=True)); print(result['status'],result['detail']); sys.exit(result['status']!='pass')" examples/emc/nf2ff.json runs/emc-full-wave
```

## Conducted emissions

BoardLab extracts the trace widths and lengths, checks reference copper under the route, and computes nominal series R/L and shunt C for a short microstrip. A Norton noise source with a specified parallel impedance excites the DUT pad. The opposite pad sees an RF measurement network with a 50 µH feed inductance, 5 Ω series feed resistance, 0.1 µF receiver coupling capacitor and 50 Ω receiver. Ngspice returns the transfer impedance at every requested frequency. Multiplication by each specified RMS current gives the receiver voltage in dBµV. Real LISNs have a calibrated impedance and insertion loss. [Measurement setup and LISN example](https://www.tek.com/en/datasheet/50-mh-lisn-tektronix-emc-pre-compliance)

The receiver model resolves steady individual sinusoidal lines separated by more than the requested RBW. The supplied amplitude is the line's RMS amplitude at the specified terminal. Burst noise, modulated sidebands within one RBW, receiver filter shape, quasi-peak charge/discharge behavior and detector sweep time need separate models. The recorded result states which limits were applied.

## Radiated emissions

The fast `image_current` engine integrates the retarded vector potential along the actual conductor centerline, its terminal legs and its image in an ideal infinite conducting reference plane. It uses six-point Gaussian quadrature and the full observation distance for each segment. It assumes uniform differential current and homogeneous air and enforces a maximum route length of one tenth of a guided wavelength. The reported maximum is sampled over the upper hemisphere. A regression test compares the far-zone field to the analytic electrically small loop solution. [University of Illinois antenna equations](https://courses.grainger.illinois.edu/ece458/458sp20.pdf#page=30)

The `openems_nf2ff` engine reads the selected signal track and pad polygons, finite reference copper and substrate outline from the saved KiCad board. A vertical lumped port drives the specified pad against the reference. An independent vertical port terminates the far pad at the configured resistance. The dielectric is homogeneous, the modeled surfaces are perfect conductors and the finite simulation volume has PML boundaries. Only the selected interconnect and reference conductors are present. Real enclosures, connectors, leads, common-mode cable currents and unrelated PCB sources need additional geometry and excitation.

OpenEMS records complex E and H on a closed surface. Its NF2FF transform yields the field at the specified radius for each queried angle and frequency. BoardLab divides by the simulated drive-port current and multiplies by the supplied RMS current. For each tone it reports the greatest total field found on the sampled sphere. Two meshes must meet the time-domain energy-decay criterion and agree within the configured per-frequency field tolerance. Linear field magnitude and dBµV/m are both retained. This grid comparison and the finite angular search quantify two specific numerical checks. [openEMS NF2FF data definitions](https://docs.openems.de/en/stable/concepts/nf2ff.html)

## Reading a result

Positive margin in dB means the estimate is below its supplied design limit. For the fast example, 2 µA RMS at 1 MHz produces 39.497 dBµV at the receiver against a 55 dBµV mask. Increasing that source by a factor of ten produces 59.497 dBµV and fails the mask by 4.497 dB. At 200 MHz and 3 m, the image-current estimate is 4.562 dBµV/m for 1 mA RMS. A factor of 100 increase to 100 mA gives 44.562 dBµV/m and exceeds the supplied 40 dBµV/m limit.

The comparison covers the modeled path, assigned harmonic amplitudes, selected frequencies, receiver distance and sampled directions. Whole-product emissions and immunity qualification, transient tests and regulatory certification require separate evidence.

## Finite-board verification

The native openEMS 0.37.0 / CSXCAD 0.7.0 run used the saved 4.2-permittivity core and its 0.018 loss tangent at the pulse center. The 121,275-cell mesh reached −50.01 dB residual energy in 23,902 timesteps. The 207,888-cell mesh reached −52.41 dB in 30,668 steps. The field was sampled every 15° on a 3 m sphere for 100 µA RMS at the driven pad. The solver time on this machine under concurrent load was 181 and 393 seconds respectively.

| Frequency | Coarse field (dBµV/m) | Fine field (dBµV/m) | Difference (dB) |
|---|---:|---:|---:|
| 1 GHz | 8.674 | 8.635 | 0.039 |
| 1.5 GHz | 16.562 | 15.537 | 1.026 |
| 2 GHz | 27.679 | 25.922 | 1.757 |

Both meshes must meet the energy, refinement and limit checks for the analysis to pass. The independently replayed [100 µA spectrum](verification/quiet.json) lies below the 65 dBµV/m engineering mask at all three tones. For the [20 mA spectrum](verification/over-limit.json), the fine-mesh 2 GHz field rises to 71.942 dBµV/m and exceeds the mask by 6.942 dB.

`replay_nf2ff.py` reads both native complex HDF5 far-field patterns and the saved drive-current waveforms. It recomputes the maximum angular field and single-sided terminal-current spectrum independently. Replay requires NumPy and h5py. The second command exits with status 2 for the expected limit crossing.

```powershell
python examples/emc/replay_nf2ff.py
python examples/emc/replay_nf2ff.py --current-rms-a 0.02
```
