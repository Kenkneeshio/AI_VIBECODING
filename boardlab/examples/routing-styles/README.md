# Angled route with curved, tapered escapes

The [native router rules](rules.json) reshape TX between TP1.1 and TP2.1 on the [two-layer characterization board](../precompliance/characterization.kicad_pcb). The other nets stay fixed. The router generates a 1.4 mm offset corridor with 30° entries, applies tangent fillets with 1.15 mm centerline radius, and gives each pad 0.60 mm of narrow escape followed by 3.0 mm of stepped taper.

Saved trace widths are 0.18, 0.24, 0.30, 0.36, 0.42 and 0.48 mm. The two bends cross width boundaries and therefore contain four native editable KiCad arcs in total. The centerline measures 24.721969 mm against a specified 24.65–24.85 mm window. Native KiCad DRC found zero violations and zero opens. This example verifies copper geometry. Electromagnetic behavior depends on the application and stackup.

```powershell
& 'C:/Program Files/KiCad/9.0/bin/python.exe' route_board.py examples/precompliance/characterization.kicad_pcb runs/angled/characterization.kicad_pcb --rules examples/routing-styles/rules.json --report runs/angled/report.json
```

Use the same rules object under a BoardLab profile's `routing` property. `only_nets` scopes all editing. Each custom shape needs exactly two terminal pads and a declared `source_pad`. A positive `offset_mm` follows the normal vector (−dy, dx) in KiCad board coordinates from the source toward the destination. `entry_angle_deg` accepts 5° to 80°. Alternatively, supply `waypoints_mm` as one to twelve interior absolute board coordinates and omit offset and entry angle. A requested `fillet_radius_mm` must fit all corners and exceed half the trunk width. Intersecting paths and hairpins are rejected.

`taper_steps` specifies two to sixteen intermediate widths, equally spaced between `neckdown_width_mm` and `width_mm`. Each intermediate width occupies `taper_length_mm / taper_steps` at both ends. The centerline length includes arc lengths. The router reconstructs the required geometry on reload and checks the widths and their longitudinal extents. Locked or branched existing copper cannot be replaced by a planned two-terminal shape. This first implementation uses straight and circular PCB primitives on one layer between common-layer pads.
