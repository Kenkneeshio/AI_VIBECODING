# Altium schematic reader

BoardLab ships the MIT-licensed schematic reader, geometry writer and KiCad syntax helpers from `lucatib/kicad-mcp` in `schdoc-reader-8be18f0.zip`. Its upstream revision is `8be18f0ea68754f32112c35cea5157d3f614c695`. The archive contains readable Python sources and the original copyright notice and license. Its SHA-256 is `c9799e2fb77b778f53636ac03175fd14414fe8a7f0f6ca526df4bac5044e4371`. [Upstream source](https://github.com/lucatib/kicad-mcp/tree/8be18f0ea68754f32112c35cea5157d3f614c695/src/kicad_mcp/altium) · [Upstream license](https://github.com/lucatib/kicad-mcp/blob/8be18f0ea68754f32112c35cea5157d3f614c695/LICENSE)

The package lives under the private import name `boardlab_altium`. BoardLab passes its pinned olefile reader, selects the KiCad 9 schematic syntax, writes project symbol libraries, and reopens every conversion using the user's KiCad CLI. The project libraries contain the source's placed symbols and graphical pin geometry. Imports preserve the Altium footprint model name as a field. The report includes external library declarations, source simulation and signal-integrity model types without a KiCad mapping, graphic approximations, and skipped records. BoardLab's native SPICE analyses require a usable KiCad simulation circuit and appropriate device models. [KiCad CLI documentation](https://docs.kicad.org/9.0/en/cli/cli.html)

| Operation | Verified scope |
|---|---|
| Read a sheet | Altium binary CFB and ASCII record streams. Two licensed binary designs reopened in KiCad 9.0.7 with 18 and 80 physical references. Project libraries also exported with KiCad's symbol CLI. |
| Read a hierarchy | A single root and its referenced children convert to native sheet files. Tests include a nested source path and a binary child. Missing sheets, cycles, ambiguous basenames, unconnected roots and Altium Repeat channels stop conversion. The source project reports variant names separately. |
| Publish a changed Altium sheet | A Windows CFB writer or the ASCII record writer changes single-sheet passive R/C/L values in a new SchDoc. An Altium expression such as `=Value` keeps its binding. Publication requires matching KiCad component values and net-to-pin membership after re-import. Multi-sheet passive changes, ambiguous values or edits to other geometry require a separate mapping. |
| Publish an unchanged sheet | The original file can be copied byte-for-byte. Its source child documents must accompany it at their original relative paths. |

The SCHDOC tests use the published CH340G and Chibi Chip files under `examples/altium`. Each design has its source license and upstream manifest. Native verification here compares KiCad exports. The installation did not run Altium Designer.
