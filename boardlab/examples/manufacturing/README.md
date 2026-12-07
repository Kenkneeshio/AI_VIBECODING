# Fabrication, assembly balance and test access

The assembly coupon starts with a 0.22 mm escape on one end of an 0805 resistor and a 0.80 mm escape on the other. Its front-side test lands are 1.00 mm wide. The example fixture requires 1.20 mm of exposed copper, so the initial board fails both assembly balance and probe coverage. The footprint pads, schematic and four original testpoints remain part of the design.

Run the project from the BoardLab checkout with KiCad’s Python.

```powershell
& 'C:/Program Files/KiCad/9.0/bin/python.exe' boardlab.py examples/manufacturing/assembly.kicad_pcb --config examples/manufacturing/boardlab.json --out runs/manufacturing-demo
```

The supplied thresholds and authorized test locations are illustrative. Replace them with values from the intended fabricator, assembly process and fixture supplier.

## Fabrication and tombstoning

The fabrication check runs KiCad DRC on a private board copy. It applies the requested minimum track width, copper clearance, drill and via annular width to a temporary project profile. Higher project minimums continue to apply. The saved native report identifies the offending geometry and actual dimension.

The assembly check compares the two component-side pads of each selected populated SMT passive. It measures native pad polygon area, estimates the pad-defined paste aperture using KiCad’s solder-paste margins, and samples same-net tracks, filled zones, vias and neighboring pads around each end. Each sample belongs to the nearest terminal. The imbalance is the area difference divided by the larger area. Unequal nearby via counts are also reported. The aperture estimate applies to ordinary two-pad rectangles, rounded rectangles, circles and ovals. Windowed, custom or separately drawn paste requires a process-specific stencil review.

Here the 1 mm sample windows measure 0.20 and 0.80 mm² of external copper at 0.05 mm sampling pitch. The 75% mismatch exceeds the 25% threshold. The authorized repair widens the narrow, straight, unlocked escape to 0.80 mm. Both ends then measure 0.80 mm². Candidate repair requires an unambiguous endpoint segment on each end within the specified maximum length. A nearby copper pour, via, asymmetric paste aperture or dissimilar pad geometry limits what a width edit can correct. The metric screens geometric imbalance. Paste alloy, stencil release, placement, part metallization and the oven profile also affect tombstoning.

## Probe access

The production fixture specifies required nets, a probing side, minimum exposed diameter and center-to-center pitch. BoardLab tests undrilled standard SMT probe lands from the KiCad TestPoint library. Additional open contact footprints may be nominated with `probe_refs` patterns after confirming physical accessibility. A selected probe must share a physical copper island with the net’s component terminals. Checks also include the layer’s mask opening, opposite-side placement, neighboring component courtyards and simultaneous fixture pitch. Through-hole or off-center probing, conformal coatings, custom contacts and fixture force require suitable fixture models.

The example authorizes two candidate positions on existing copper. BoardLab adds genuine 1.50 mm round probe footprints at (104, 89) mm on AGND and (118, 89) mm on DGND. The footprints are board-only and excluded from the BOM and placement files. The two probe centers are 14 mm apart. Final probe coverage is 2/2.

Each repair rechecks the saved candidate and requires fewer outstanding findings. BoardLab also compares DRC, unconnected items and schematic parity by violation type and item identity. Without a matching schematic the report records deferred parity. Candidate batches that conflict can retry subsets of the authorized edits. `max_fix_trials` bounds the number of local candidate combinations and defaults to 12. Private candidates leave the input board intact.

The independent KiCad 9 RoyalBlue54L-Feather demo also provided a real probe-access case. Native 2.00 mm back-side pads TP1, TP3 and TP2 gave simultaneous access to SWDIO, SWDCLK and reset with a 2.00 mm fixture pitch. Its original board hash and the illustrative profile are recorded in the validation output.

Run the regression suite with `python -m unittest discover -s tests -p test_manufacturing_suite.py -v` using KiCad’s Python.
