// Compare two reports produced by inspect.mjs. The Altium files remain untouched.
import { readFile, writeFile } from "node:fs/promises";
const [beforePath, afterPath, destination] = process.argv.slice(2);
if (!beforePath || !afterPath || !destination) throw Error("usage: node compare.mjs BEFORE.json AFTER.json DELTA.json");
const read = async (f) => JSON.parse(await readFile(f, "utf8"));
const before = await read(beforePath), after = await read(afterPath);
const equal = (a,b) => JSON.stringify(a) === JSON.stringify(b);
if (before.schema !== 1 || after.schema !== 1 || before.detection.documentKind !== after.detection.documentKind)
    throw Error("Independent reports must share a schema and Altium document kind");
const delta = { parser: after.parser, kind: after.detection.documentKind,
    beforeSha256: before.sourceSha256, afterSha256: after.sourceSha256,
    countsBefore: before.counts, countsAfter: after.counts, fields: {} };
// Compare ordered native record arrays. An insertion can shift following entries.
for (const key of ["components","nets","tracks","arcs","vias"]) {
    if (!Array.isArray(before[key]) && !Array.isArray(after[key])) continue;
    const a = before[key] ?? [], b = after[key] ?? [], rows = [];
    for (let i=0; i<Math.max(a.length,b.length); i++) {
        if (!equal(a[i],b[i])) rows.push({ index: i, before: a[i] ?? null, after: b[i] ?? null });
    }
    delta.fields[key] = { before: a.length, after: b.length, changedIndexes: rows.length, edits: rows };
}
await writeFile(destination, JSON.stringify(delta,null,2)+"\n");
console.log(JSON.stringify(Object.fromEntries(Object.entries(delta.fields).map(([k,v])=>[k,v.changedIndexes]))));
