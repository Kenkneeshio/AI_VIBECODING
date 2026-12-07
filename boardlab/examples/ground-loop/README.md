# Board and external ground loops

The StickHub example uses two ground pins, J7.4 and J8.4, on Stefan Hamminga’s USB hub. Their connected GND copper provides one return path. A hypothetical cable and shield connected to an enclosure stud provide the second. The test supplies a 20 mV ground-potential difference. The external paths, source amplitude and equivalent impedances are declared fixture assumptions. The example does not characterize an assembled StickHub or attached USB equipment.

From the BoardLab directory, run the installed KiCad demo with KiCad’s Python.

```powershell
$pcb = 'C:/Program Files/KiCad/9.0/share/kicad/demos/stickhub/StickHub.kicad_pcb'
& 'C:/Program Files/KiCad/9.0/bin/python.exe' ground_loop_suite.py $pcb --config examples/ground-loop/stickhub.json --out runs/ground-loop/stickhub
```

The 200 mΩ total resistance produces 100 mA at DC. The 1 µH total inductance reduces the current to 95.40 mA RMS at 10 kHz. The 120 mA current gate passes. Removing the shield branch breaks the external return path. Setting both source amplitudes to zero preserves the physical loop and gives zero modeled current.

The separate split-ground project measures voltage between named AGND and DGND contacts. Its schematic fits a 0 Ω jumper at R1. The fixture assigns 20 mΩ to the assembled link and joints. At DC the 20 mV external drive gives 2.00 mV across R1 and 2.80 mV between the board test contacts. The respective margins are 1.00 mV and 1.20 mV. BoardLab can run this example through its normal analysis entry point. [Split-ground project profile](../split-ground/boardlab.json)

## Modeling and interpreting results

Name every relevant board pad and external contact. For a board pad, supply its exact footprint reference, pad number and KiCad net name. Give every branch a positive resistance in ohms and a nonnegative lumped inductance in henries. Record the source of each assumed, measured or extracted value in `topology_source`. Use `board_return` for a continuous path within one net, `net_tie` for two pads in one KiCad net-tie group with a continuous, isolated etched copper bridge and `component` with `component_ref` for an installed conductive part. Model external bonds with `chassis`, `shield`, `cable` or `bond`. KiCad validates contacts and copper connectivity. A board-return net with a known copper open must be repaired before using it as a reduced port model.

For DC, include zero in `frequencies_hz` and specify `drive_v_dc`. For each positive frequency, `drive_v_rms` and `phase_deg` specify a sinusoidal voltage phasor on a branch. The positive voltage terminal and positive branch current reference are at the named `from` end. Other branches default to zero drive. The configured AC source amplitudes apply independently at each frequency. Voltage probes take `positive` and `negative` node names and an optional `max_diff_mv` limit. Differential values are reconstructed from the ngspice branch currents and the source-plus-impedance drop along a connected path. Kirchhoff current and voltage residuals are checked for each solve.

The report lists fundamental cycles, complex branch currents, differential voltages, margins and orientation. The current gate considers the physical branch carrying the largest circulating current across all sampled frequencies. The associated cycle currents use the closing branches of an input-order spanning forest. A pass requires every configured current and voltage limit to hold. The output contains the actual ngspice deck, simulator log, raw samples, board hash and viewer curves.

The board-copper branches form a reduced tree spanning the declared contacts on each connected net. A board plane contains many parallel sheet-current paths. Modeling those paths as separate loop sources would double-count copper. Use extracted impedances for the reduced board branches, and a sheet-current solve when the plane’s internal distribution matters. Additional chassis contacts, EMI capacitors and other unmodeled return paths can change both the loop count and the measured voltages. This solver covers explicitly declared, electrically short series R/L paths with their impressed voltages.
