"""Recheck the CH340G native writeback against pinned inputs using public file bytes."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from altium_ole import open_ole


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_streams(path):
    with open_ole(path) as doc:
        return {"/".join(key): doc.openstream(key).read() for key in doc.listdir()}


def framed_records(data):
    offset = 0
    records = []
    while offset < len(data):
        assert offset + 4 <= len(data)
        size = int.from_bytes(data[offset:offset+4], "little") & 0xffffff
        end = offset + size + 4
        assert end <= len(data)
        records.append(data[offset:end])
        offset = end
    return records


def validate(package):
    if not __debug__:
        raise RuntimeError("Run the audit with Python assertions enabled (omit -O).")
    source = ROOT / "examples/altium/ch340g"
    package = package.resolve()
    name = "USB_Serial_CH340G"
    manifest_file = package / "BoardLab-writeback.json"
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    provenance = json.loads((source / "BOARDLAB-PROVENANCE.json").read_text(encoding="utf-8"))
    pinned = {item["file"]: item["sha256"] for item in provenance["files"]}
    assert manifest["status"] == "verified"
    assert (package / manifest["selected"]).resolve() == package / (name + ".PrjPcb")
    assert (package / manifest["verification_file"]).resolve() == manifest_file
    result = {"status": "pass", "manifest_sha256": digest(manifest_file), "unchanged_files": {}}
    for filename in ["LICENSE", name + ".PrjPcb"]:
        assert digest(source / filename) == pinned[filename]
        assert (package / filename).read_bytes() == (source / filename).read_bytes()
        result["unchanged_files"][filename] = digest(package / filename)
    with tempfile.TemporaryDirectory() as scratch:
        for kind, extension, changed_path in [("pcb", ".PcbDoc", "Tracks6/Data"), ("schematic", ".SchDoc", "FileHeader")]:
            before, after = source / (name + extension), package / (name + extension)
            entry = manifest["documents"][kind]
            assert entry["sha256"] == digest(after) == entry["verification"]["output_sha256"]
            assert entry["verification"]["source_sha256"] == digest(before) == pinned[before.name]
            old, new = read_streams(before), read_streams(after)
            assert old.keys() == new.keys()
            assert [k for k in old if old[k] != new[k]] == [changed_path]
            a, b = old[changed_path], new[changed_path]
            semantic = []
            for label, document in [("before", before), ("after", after)]:
                output = Path(scratch) / (kind + "-" + label + ".json")
                subprocess.run(["node", str(ROOT / "tool-data/altium/altiumts/inspect.mjs"), str(document), str(output)], check=True, capture_output=True)
                semantic.append(json.loads(output.read_text(encoding="utf-8")))
            assert semantic[0]["counts"] == semantic[1]["counts"]
            row = {"source_sha256": digest(before), "output_sha256": digest(after), "streams": len(old), "unchanged_streams": len(old)-1, "changed_stream": changed_path, "independent_reader": semantic[0]["parser"], "counts": semantic[0]["counts"]}
            if kind == "pcb":
                mismatches = [i for i, pair in enumerate(zip(a, b)) if pair[0] != pair[1]]
                assert len(a) == len(b)
                old_width, new_width = (v.to_bytes(4, "little") for v in (157480, 196850))
                offset = next(i for i in range(max(0,mismatches[0]-3),mismatches[0]+1) if a[i:i+4] == old_width and b[i:i+4] == new_width)
                assert a[:offset] + new_width + a[offset+4:] == b
                original, modified = semantic[0]["tracks"], semantic[1]["tracks"]
                assert [i for i, v in enumerate(original) if v != modified[i]] == [387]
                first, second = original[387], modified[387]
                assert dict(first, widthMils=19.685) == second and first["widthMils"] == 15.748
                assert semantic[0]["nets"][first["netIndex"]] == "NetLED1_1"
                for group in ("nets", "components", "arcs", "vias"):
                    assert semantic[0][group] == semantic[1][group]
                row.update(track_index=387, net="NetLED1_1", native_byte_offset=offset, changed_byte_offsets=mismatches,
                           width_mils=[first["widthMils"], second["widthMils"]], start_mils=first["startMils"], end_mils=first["endMils"])
            else:
                records, changed = framed_records(a), framed_records(b)
                assert len(records) == len(changed)
                # Frame zero identifies the document. Record indices exclude that frame.
                assert [i for i, v in enumerate(records) if v != changed[i]] == [56]
                assert records[56][4:].count(b"|Text=1.5K|") == 1
                assert records[56][4:].replace(b"|Text=1.5K|", b"|Text=2.21K|") == changed[56][4:]
                original, modified = semantic[0]["components"], semantic[1]["components"]
                assert [c["designator"] for i,c in enumerate(original) if c != modified[i]] == ["R4"]
                r4 = next(c for c in original if c["designator"] == "R4")
                params = {p["name"]:p["text"] for p in r4["parameters"]}
                assert params["Value"] == "1.5K" and params["Comment"] == "=Value"
                r4["parameters"][next(i for i,p in enumerate(r4["parameters"]) if p["name"] == "Value")]["text"] = "2.21K"
                assert original == modified
                row.update(record_index=55, frame_count=len(records), component="R4", parameter="Value", before="1.5K", after="2.21K", comment_expression="=Value")
            result[kind] = row
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", nargs="?", type=Path, default=ROOT / "examples/altium/verified-ch340g",
                        help="Directory containing the paired native project and BoardLab-writeback.json")
    print(json.dumps(validate(parser.parse_args().package), indent=2))
