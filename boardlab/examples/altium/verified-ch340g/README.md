# CH340G native Altium write-back example

Open [USB_Serial_CH340G.PrjPcb](USB_Serial_CH340G.PrjPcb) to inspect the paired schematic and layout. BoardLab modified this copy of David Refoua’s USB-to-serial adapter on December 6, 2026. The design and its modifications are provided under the project’s GPL-3.0 license. The original source documents, upstream readme and pinned file digests are in the [source fixture](../ch340g). [Upstream design at the tested revision](https://github.com/DRSDavidSoft/USB-to-Serial_CH340G/tree/5033bc499a2ebcdd0ae80a7480a90e94c7ca5b8f) · [License](LICENSE)

| Native document | Change |
| --- | --- |
| `USB_Serial_CH340G.PcbDoc` | Widened the top-copper track on `NetLED1_1` from 0.40 to 0.50 mm, preserving the original endpoints. |
| `USB_Serial_CH340G.SchDoc` | Changed R4’s value from 1.5 kΩ to 2.21 kΩ. The schematic comment still displays the `=Value` parameter. |

The [width-optimization profile](../ch340g-width.json) uses a 5 mA example load and 35 µm copper. Widening the trace reduced the modeled DC drop from 13.76 µV to 11.00 µV. The R4 value change demonstrates schematic editing and was applied separately. KiCad counted zero opens and 263 existing physical DRC findings before and after the width change. Native Altium Designer DRC and hardware measurements remain outstanding.

The [write-back manifest](BoardLab-writeback.json) contains the source and output hashes and the native re-import results. Its file paths resolve relative to this directory. The [independent audit](../../../tool-data/altium/evidence/README.md) provides the commands to compare this copy against the original native files.
