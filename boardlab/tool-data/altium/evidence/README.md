# Reproduce the native CH340G write-back audit

The audit compares the [original Altium project](../../../examples/altium/ch340g) with the [edited example](../../../examples/altium/verified-ch340g). It hashes the original files against their upstream provenance, inspects the compound-file streams, and reads both designs with the independent `altiumts` 0.0.97 parser. The [saved audit](paired-native-audit.json) records the file digests, native record counts, changed fields and track endpoints.

Use Python 3, Node.js and npm. Run these commands from the checkout root. The npm command installs the locked verification dependencies. The Python checker uses the `olefile` wheel bundled with BoardLab.

```sh
npm ci --prefix tool-data/altium/altiumts --ignore-scripts --no-audit --no-fund
python tool-data/altium/evidence/check_pair.py
```

The checker prints JSON and exits with status 0 when the comparison passes. It accepts an optional directory containing the same pair of edited CH340G files and its manifest. For example, `python tool-data/altium/evidence/check_pair.py examples/altium/verified-ch340g` checks the bundled example explicitly.

Three bytes changed in the four-byte width field of top-layer track 387 on `NetLED1_1`. Both endpoints, all 626 track records and the other 114 PCB streams were retained. In the schematic, a single parameter record acquired the new R4 value and its updated record length. The schematic's other two streams were identical. The project file and license matched upstream byte for byte. These results establish what changed on disk. Electrical results and the outstanding native Designer checks are described with the [edited project](../../../examples/altium/verified-ch340g/README.md).
