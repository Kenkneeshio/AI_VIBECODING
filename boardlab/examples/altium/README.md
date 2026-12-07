# Native Altium interoperability fixtures

These files were published by their respective hardware designers. BoardLab downloads the original bytes at a pinned revision. Each directory includes the upstream README, licensing information and `BOARDLAB-PROVENANCE.json` with the URL, Git blob ID, length and SHA-256 for every original file.

| Project | Native files and independent baseline | Source |
| --- | --- | --- |
| NE555 LED blinker | `ne555/Altium/LED_Blinker.PrjPcb` references the supplied `Blinker.SchDoc`, `Blinker.PcbDoc` and `LED_Blinker.BomDoc`. The schematic has 7 components and 22 pins. The PCB has 7 placed components, 7 nets, 20 pads, 60 track records, 4 arcs and no vias. | [Noureddine, MIT](https://github.com/n0ureddine-dev7/LED-Blinker-NE555-Altium/tree/8093d85d85444eca31bfee8f955c92ce310101fd) |
| CH340G USB-to-serial adapter | `ch340g/USB_Serial_CH340G.PrjPcb` references the supplied `USB_Serial_CH340G.SchDoc` and `USB_Serial_CH340G.PcbDoc`. The schematic has 18 components and 64 pins. The PCB has 17 placed components, 20 nets, 60 pads, 626 track records, 26 arcs and 18 vias. | [David Refoua, GPL-3.0](https://github.com/DRSDavidSoft/USB-to-Serial_CH340G/tree/5033bc499a2ebcdd0ae80a7480a90e94c7ca5b8f) |
| Chibi Chip | The published `chibi-chip/01micro.SchDoc` contains 85 components. The published `micro-ltc-pvt1g.PcbDoc` has 80 placed components, 47 nets, 716 pads, 5,316 track records, 536 arcs and 100 vias. The upstream project names `micro-ltc-pvt1e.PcbDoc` and `import-primitives.PcbDoc`, both absent from that revision. Use the two distributed native documents individually, or use the original project to exercise missing-file reporting. | [Chibitronics, CERN-OHL-1.2](https://github.com/chibitronics/ltc-chibichip-hardware/tree/8516df2cd62a80136ce3602cf4cf32ea82bea275) |

PCB track counts include all primitive owners and layers, including footprint artwork. Component and pad counts reflect the reader’s interpretation of each native source. The optional Altium installation libraries and generated manufacturing reports referenced by the authors are outside these source fixtures. The Chibi Chip license text accompanies its original licensing notice. [License text](https://spdx.org/licenses/CERN-OHL-1.2.html)

## Independent verification

The validation reader uses local Node.js and the pinned MIT-licensed `altiumts` 0.0.97 package. It opens the actual compound binary and records detector results, file digest and semantic fields in JSON. On a schematic these include owned component parameters and positions. On a PCB they include references, nets, track endpoints and widths, and via positions and drills. Use different output files to compare an original and a BoardLab native candidate.

```powershell
npm ci --prefix tool-data/altium/altiumts --ignore-scripts --no-audit --no-fund
New-Item -ItemType Directory -Force runs | Out-Null
node tool-data/altium/altiumts/inspect.mjs examples/altium/ne555/Altium/Blinker.PcbDoc runs/ne555-pcb.json
```

After inspecting a candidate the same way, run `node tool-data/altium/altiumts/compare.mjs BEFORE.json AFTER.json DELTA.json`. The delta lists native record counts and every differing component, net, track or via index present in the reader's snapshots. Its track coordinates, widths and via dimensions are in mils. Raw counts alone cannot demonstrate that a requested edit survived native serialization.

The paired CH340G native project was checked this way. In the binary SchDoc, R4’s `Value` changed from `1.5K` to `2.21K`. Its displayed `Comment` remained bound to `=Value`. The other 17 component snapshots matched and the total stayed at 814 records. In the binary PcbDoc, native track 387 on `NetLED1_1`, top copper, widened from 15.748 to 19.685 mil (0.40 to 0.50 mm). Both endpoints and the assigned net stayed the same. The compound-file verifier confirmed byte-identical contents in the other 114 PCB streams. [Native audit and digests](../../tool-data/altium/evidence/paired-native-audit.json)

Run `python -m unittest discover -s tests -p test_altium_cfb.py -v` on Windows to exercise the compound writer and independent OLE reader. The storage tests change temporary stream payloads to force allocation transitions, including 4,095 to 4,096 bytes, and verify every unrelated stream against the original. The domain-specific Altium tests perform the separate semantic checks. [Open-source acceptance reader](https://github.com/tscircuit/altiumts)
