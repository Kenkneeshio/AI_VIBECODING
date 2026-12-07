# Crosstalk on two independent traces

The [characterization board](../precompliance/characterization.kicad_pcb) includes two parallel traces labeled DP and DN. This test bench drives DP alone and terminates DN at both ends. It uses the names from the board while explicitly operating the conductors as independent signals. The 1 V source steps in 100 ps through 50 Ω. Each of the other three ports terminates into 50 Ω.

The source sits on the J1.1 side of DP. The victim's near and far ports lie on the J1.2 and J2.2 sides. The simulated ports are 2.1 mm inside each pad center. The uniform 19.8 mm section has two 0.180 mm traces, a 0.840 mm edge gap and a continuous B.Cu ground plane. The adapter reads the actual track, pad and filled-zone geometry from the KiCad board.

| Victim metric | Peak magnitude | Relative to 1 V source | Numerical sensitivity | Profile limit | Guarded margin |
|---|---:|---:|---:|---:|---:|
| Near end | 7.497 mV | −42.50 dB | 0.403 mV | 50 mV | +42.099 mV |
| Far end | 9.033 mV | −40.88 dB | 0.338 mV | 30 mV | +20.629 mV |

The [passing profile](profile.json) applies the limits above. A [0.5 mV budget](tight-limits.json) fails at both ports with the same physical board. Margin subtracts the simulated peak and the change between the two field meshes from the budget. A separate mesh-sensitivity limit defaults to 5 mV. The reported decibel reference is the open-circuit source voltage.

Running the identical drive and termination bench on the [impedance-tuned layout](../impedance/README.md) changed the predicted peaks to 26.311 mV near end and 26.171 mV far end. That layout has wider 0.300 mm conductors and a narrower 0.280 mm gap. A 15 mV budget would pass the original wider-spaced layout and fail the impedance-tuned layout at both ends when these two nets carry independent signals.

## Field and transient models

atlc calculates odd and even characteristic impedance and effective permittivity for the symmetric, coupled cross-section. For this board the refined solution gives 73.628 Ω and 112.627 ps for the even mode and 70.644 Ω and 109.624 ps for the odd mode. The adapter builds two lossless ngspice transmission lines using those impedances and delays. Their terminal mapping uses half-sum and half-difference voltages and the corresponding sum and difference currents. Independent physical source and load resistors permit reflections. [atlc project](https://atlc.sourceforge.net/) · [ngspice transmission-line documentation](https://ngspice.sourceforge.io/docs/ngspice-manual.pdf)

The model covers a uniform pair of equal-width, parallel top-side microstrips over one continuous grounded plane. The board geometry sets the coupled length and the report identifies both section boundaries and pad centers in millimeters. It excludes launch discontinuities, bends outside the section, high-frequency attenuation, additional coupled conductors and connected IC pin models. The transient includes reflections within its recorded observation window.

Three closed-form tests exercise the modal port mapping. Equal modes cancel at both victim ports. Equal modal impedance with 20 ps of modal skew produces a 250 mV far-end pulse for a 1 V source into 50 Ω. Equal delay with geometric-mean terminations cancels the far-end response while the near-end voltage matches the modal voltage-divider calculation.

## Files and API

`analyze_crosstalk(board, output_dir, config, on_progress=None)` returns a structured verdict and writes `crosstalk.json`. The `source_pad` setting selects the driven terminal, such as `J1.1`. Omitting it selects the first aggressor pad when sorted by board X, then Y. The report identifies near and far anchors, section coordinates, modal results, peak voltage and time, dB, mesh change and voltage margin.

`crosstalk-curves.json` holds signed victim voltages in mV against time in ps. Both field meshes retain their ngspice deck, log and full `waveform.dat` inside `crosstalk/check/` and `crosstalk/refined/`. The data columns are time in seconds followed by near/far aggressor and near/far victim voltages in volts. The trace viewer preserves extrema while reducing the number of plotted samples.

Run the acceptance tests with KiCad's Python and the locally installed atlc and ngspice executables.

```powershell
& 'C:/Program Files/KiCad/9.0/bin/python.exe' -m unittest discover -s tests -p 'test_crosstalk.py' -v
```
