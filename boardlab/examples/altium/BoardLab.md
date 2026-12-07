# BoardLab for Altium designs

Run these commands from the BoardLab checkout. The first reads a saved project. The second tries an in-place width edit, checks the resulting board and writes a new native project. Each invocation creates a separate run. Append `-View` for live visualization and replay.

```powershell
.\Run-BoardLab.ps1 examples/altium/ch340g/USB_Serial_CH340G.PrjPcb
.\Run-BoardLab.ps1 examples/altium/ch340g/USB_Serial_CH340G.PrjPcb -Config examples/altium/ch340g-width.json
```

Use `.PrjPcb` for a paired project. BoardLab reads its declared `DocumentPath` entries, including files whose basenames differ. With multiple PCB documents, set `altium.board` to a project-relative path. Use `-Stage schematic` to work on a schematic before placement. You can also open a single `.SchDoc` or binary `.PcbDoc` directly. A board-only run defers schematic checks.

The initial run defaults to analyzing saved copper. Specify electrical operating conditions and acceptance limits in a profile, then select `"mode": "optimize"`. The [CH340G profile](ch340g-width.json) assigns an illustrative 5 mA load and 35 µm copper, tries a 0.50 mm width on the routed LED net, and limits that path's modeled DC drop to 12 µV. The in-place width mode preserves trace endpoints, copper layers, locks and the polygon fills stored in the Altium board.

## Native output

An Altium optimization requests native write-back by default. Set `"altium": {"write_back": false}` to keep only the converted design and its results. In `report.json`, `selected` identifies the KiCad artifact, `selected_altium` identifies the new native artifact, and `altium.write_back` records its verification. An unchanged native document is copied byte-for-byte. The entire native package is published after all requested edits verify. Unsupported changes return a review finding and the selected KiCad design remains available.

The board writer supports widths and paths of unlocked straight tracks and circular arcs on an existing net and outer copper layer. It can reuse matching primitives or append supported v6 records. It verifies the selected shape, preserved copper pours, connectivity and KiCad DRC after native re-import. Via and padstack changes, component movement, plane edits, inner-layer rerouting and arbitrary primitive deletions currently require editing in Altium Designer. The schematic writer supports passive R, L and C value edits on single-sheet schematics. It preserves the original parameter expression when the displayed value comes from another Altium parameter. Hierarchical imports retain their sheet structure. Inspect `altium-import.json` for unsupported records, approximated graphics, unmapped footprint models and project variants.

To write already-edited KiCad files back to the source documents of a previous BoardLab import, pass a new output directory. Keep the candidate's project settings, design rules and schematic dependencies beside the edited files. The exporter checks the archived sources and baseline hashes, verifies each edited document, and saves its proof in the native output directory. Either edit argument can be used on its own.

```powershell
.\Write-BoardLabAltium.ps1 -Run $importRun -Board $editedBoard -Schematic $editedSheet -Out $newNativeProject
```

Open the native output in Altium Designer and run its project validation and rule checks before fabrication. Native write-back checks the data on disk through independent reads. KiCad evaluates its imported rules, and Altium Designer evaluates the source tool's rule priorities, variants, repour behavior and library assignments. The test fixtures, original licenses and independent parser instructions are in the [fixture inventory](README.md).

## Measured results

- On the CH340G board, the 0.40 → 0.50 mm LED-net edit reduced modeled drop from 13.76 to 11.00 µV. Both candidates had zero open connections. The original physical DRC findings persisted, and XT1 appeared only in the schematic. Run the second command above to generate the comparison and replay.
- A second export combined that board change with an R4 value change from 1.5 kΩ to 2.21 kΩ. The native SchDoc kept the Altium `=Value` expression. Open the edited `.PrjPcb` with its accompanying `.PcbDoc` and `.SchDoc` to inspect both changes. The audit records the original and output file digests, the changed records and the counts of identical streams. [Verified native project](verified-ch340g/) · [Write-back evidence](../../tool-data/altium/evidence/paired-native-audit.json)
- A changed-path test replaced part of the straight LED connection with a circular arc. Re-import from the native `.PcbDoc` preserved the arc, zero opens and the original DRC finding count. [Native board write-back tests](../../tests/test_altium_writeback.py)
- The independently published NE555 example uses different basenames for its project and documents. The pin comparison matched all seven schematic-to-PCB net memberships, including five differently named nets. Run BoardLab on [the NE555 project](ne555/Altium/LED_Blinker.PrjPcb) to generate its report.
