# Pad-to-plane connections and via arrays

`coupon.kicad_pcb` contains two real GND pours, a 4 mm round SMD land, a plated reference contact and a DATA path with two routed layer changes. Use `fixture.json` as `analyses.via_design`. The source coupon has zero DRC violations and zero opens. Its baseline intentionally lacks the requested via arrays and pad relief.

The default edit changes EP1.1 to four thermal spokes with a 0.35 mm gap and 0.32 mm spoke width, adds four 0.6 mm thermal vias with 0.3 mm finished hole settings and installs three ground stitching vias. The dense variant places nine thermal vias and five stitching vias. Both variants keep the same net, receiving layers, reference contact, spacing bounds, permitted counts and DATA transition target. These are physical layout conditions. Temperature rise, current distribution and manufacturability under the selected fabrication process require corresponding solver or fabrication checks.

## Connection settings

A `connections` entry names the physical pad, net, layer, and requested `style` of `solid`, `thermal` or `isolated`. Each change affects the named pad's local override. KiCad stores this setting across the pad, so a through-pad with another intersecting same-net zone on a different layer is rejected. Other pads and zone defaults retain their design settings. Select a named plane by `zone_uuid` if overlapping applicable zones make the choice ambiguous.

After refill and reload, the checker reads the settings and examines 180 radial directions just outside the perimeter of a centered round, rectangular, rounded rectangular or oval pad. The solid criterion requires at least 75% circumferential contact. Thermal requires the requested minimum number of separated filled sectors and visible relief gaps. Isolated requires zero copper contacts on this local section. The geometry test reports the observed contact fraction and spoke count. BoardLab’s thermal solver evaluates temperature separately.

## Via placement and verification

Each array has a unique `name`, a `net`, and either one `anchor_pad` or a list of `anchor_pads`. Placement uses the centroid of the pad centers, board-coordinate `offset_x_mm`/`offset_y_mm`, and optional `rotation_deg`. Specify rows, columns, x/y pitch, diameter and drill. Independent minimum and maximum pitch and maximum radius bounds constrain all variants. Use a count limit with equal minimum and maximum values for an exact target.

- A **thermal** site requires its complete sampled via land to fit inside an assigned F.Cu thermal pad. The plated barrel must reach copper in the named receiving plane.
- A **stitch** site requires copper contact on both named, distinct plane layers. It may reference a neighboring connector or pad group for placement.
- The saved plane fill must extend from inside the via annulus to beyond its edge on the same fill island. For a stronger connectivity check, specify `reference_pad` and, for a second plane, `other_reference_pad`. BoardLab then verifies that the same fill island contacts that pad on the specified layer. The example verifies TP1.1 on both planes.
- An existing via at a requested site is reused only with matching net, through span, diameter and drill. Newly created vias belong to a named BoardLab group. A revised variant can replace managed vias that lack attached tracks. Existing user vias are preserved. Locked, reassigned or routed managed holes require review before replacement.
- A **signal_transition** count requires same-net routed tracks physically touching the via on at least two distinct copper layers. Categories `thermal` and `stitch` count verified array sites. Other vias are `unclassified`. `all` counts the complete physical inventory on the selected net. Package escapes with a single trace and a pad landing can fall into the unclassified group.

The editor stages the candidate in the project directory, refills its existing zones, reloads saved copper, and runs native KiCad DRC against the candidate's project and custom rules. A new short, rule error or open rejects the edit. A concurrent outside edit also prevents replacing the candidate. The routing-stage standalone check requires no DRC errors or opens. The placement-stage check reports pre-existing unrelated opens while applying the same local connection and array requirements.

## Reproduce the layout checks

```powershell
& 'C:/Program Files/KiCad/9.0/bin/python.exe' -m unittest discover -s tests -p 'test_via_design.py' -v
& 'C:/Program Files/KiCad/9.0/bin/python.exe' -m unittest discover -s tests -p 'test_coupled_gap.py' -v
```

The via regressions exercise baseline failure, saved thermal and solid contacts, actual plane-reference continuity, dense layout replacement, repeated application, unrelated placement-stage opens, signal-transition counts, a stricter count target and rollback after an undersized annular ring. The pair-gap regression reroutes the interference board's two symmetric F.Cu traces at their original 0.30 mm width and measures the requested 0.65 mm edge gap, matched path lengths and native DRC.
