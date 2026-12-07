// Independent, local-only semantic verification with altiumts 0.0.97.
import { createHash } from "node:crypto";
import { readFile, writeFile } from "node:fs/promises";
import { parseAltiumFile } from "altiumts";

const [input, output] = process.argv.slice(2);
if (!input || !output) throw new Error("usage: node inspect.mjs <input.SchDoc|input.PcbDoc> <output.json>");
const bytes = await readFile(input);
const { detection, document: doc } = parseAltiumFile(bytes);
if (detection.container !== "cfb") throw new Error("Expected a native compound binary Altium document");
const report = { schema: 1, parser: "altiumts@0.0.97", input,
    sourceSha256: createHash("sha256").update(bytes).digest("hex"), detection };

if (detection.documentKind === "schematic-document") {
    report.counts = { components: doc.components.length, pins: doc.pins.length, wires: doc.wires.length,
        netLabels: doc.netLabels.length, records: doc.records.length };
    report.components = doc.components.map(c => {
        const children = doc.getOwnedRecords(c);
        const ref = children.find(r => r.type === "schematic-designator-record");
        const params = children.filter(r => r.type === "schematic-parameter-record");
        return { designator: ref?.text ?? c.designator, library: c.libraryReference,
            parameters: params.map(r => ({ name: r.name, text: r.text })), position: c.position };
    });
} else if (detection.documentKind === "pcb-document") {
    report.counts = { components: doc.components.length, nets: doc.nets.length, pads: doc.pads.length,
        tracks: doc.tracks.length, arcs: doc.arcs.length, vias: doc.vias.length, records: doc.records.length };
    report.components = doc.components.map(c => ({ designator: c.designator, footprint: c.footprint,
        positionMils: c.position, rotation: c.rotation, side: c.side }));
    report.nets = doc.nets.map(n => n.name);
    report.tracks = doc.tracks.map(t => ({ startMils: t.start, endMils: t.end, widthMils: t.widthMils,
        netIndex: t.netIndex, componentIndex: t.componentIndex, layer: t.layer }));
    report.arcs = doc.arcs.map(a => ({ centerMils: a.center, radiusMils: a.radiusMils,
        startAngle: a.startAngle, endAngle: a.endAngle, widthMils: a.widthMils,
        netIndex: a.netIndex, componentIndex: a.componentIndex, layer: a.layer }));
    report.vias = doc.vias.map(v => ({ positionMils: v.position, diameterMils: v.diameterMils,
        drillMils: v.holeSizeMils, netIndex: v.netIndex }));
} else {
    throw new Error(`Unsupported document kind: ${detection.documentKind}`);
}
await writeFile(output, JSON.stringify(report, null, 2) + "\n");
console.log(JSON.stringify({ kind: detection.documentKind, sha256: report.sourceSha256, counts: report.counts }));
