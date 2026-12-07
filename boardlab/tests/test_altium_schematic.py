"""Real licensed binary sheets, independent KiCad netlists and explicit hierarchy/rollback checks."""
from pathlib import Path
import shutil
import tempfile
import unittest

from altium_schematic import (CFB_MAGIC, _cli, _load, _native, discover_sheets, import_schematic,
                              select_root, sx, write_schematic)
from worker_process import run


ROOT = Path(__file__).resolve().parents[1]
USB = ROOT / "examples/altium/ch340g/USB_Serial_CH340G.SchDoc"
CHIBI = ROOT / "examples/altium/chibi-chip/01micro.SchDoc"


def parent_sheet(path, child):
    path.write_text("\n".join((
        "|HEADER=Protel for Windows - Schematic Capture Ascii File Version 5.0",
        "|RECORD=31|SHEETSTYLE=0", "|RECORD=15|UNIQUEID=ROOTBLOC|LOCATION.X=100|LOCATION.Y=200|XSIZE=200|YSIZE=100",
        "|RECORD=32|OWNERINDEX=1|TEXT=Serial", "|RECORD=33|OWNERINDEX=1|TEXT=" + child,
    )), encoding="ascii")


class SchematicAltium(unittest.TestCase):
    def test_both_published_binary_designs_and_local_libraries(self):
        for source, expected in [(USB, (18, 21, 63)), (CHIBI, (80, 60, 212))]:
            with self.subTest(source=source), tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                target = folder / "schematic.kicad_sch"
                data = import_schematic(source, target)
                self.assertEqual((data["components"], data["nets"], data["pin_nodes"]), expected)
                self.assertTrue(data["not_converted"])
                for lib in data["symbol_libraries"]:
                    exported = run([_cli(None), "sym", "export", "svg", "-o", str(folder / "svg"), str(folder / lib)],
                                   capture_output=True, text=True, timeout=45)
                    self.assertEqual(exported.returncode, 0, exported.stderr)
                self.assertTrue(list((folder / "svg").glob("*.svg")))
                if source == USB:
                    parts, nets, _, _ = _native(target, None, 60)
                    self.assertEqual(parts["R4"], "1.5K")
                    self.assertEqual(nets["CH_XI"], [("C4", "1"), ("U1", "7"), ("XT1", "1"), ("Y1", "1")])

    def test_binary_passive_writeback_and_rejections(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            baseline = folder / "baseline/board.kicad_sch"
            selected = folder / "candidate/board.kicad_sch"
            selected.parent.mkdir()
            import_schematic(USB, baseline)
            doc = sx.parse(baseline.read_text(encoding="utf-8"))
            for instance in sx.children(doc, "symbol"):
                props = {p[1]: p for p in sx.children(instance, "property")}
                if props["Reference"][2] == "R4":
                    props["Value"][2] = "2.21K"
            selected.write_text(sx.dumps(doc), encoding="utf-8")
            dest = folder / "updated.SchDoc"
            proof = write_schematic(USB, baseline, selected, dest)
            self.assertEqual(dest.read_bytes()[:8], CFB_MAGIC)
            self.assertEqual(proof["matched_nets"], 21)
            self.assertEqual(proof["storage"]["unchanged_stream_count"], 2)
            self.assertEqual(proof["changes"][0]["altium_parameter"], "Value")
            part = next(p for p in _load(dest).parts if p.designator == "R4")
            self.assertEqual((part.value, part.param("Comment").text), ("2.21K", "=Value"))
            doc.remove(next(sx.children(doc, "wire")))
            selected.write_text(sx.dumps(doc), encoding="utf-8")
            rejected = folder / "rejected.SchDoc"
            with self.assertRaisesRegex(ValueError, "passive Value"):
                write_schematic(USB, baseline, selected, rejected)
            self.assertFalse(rejected.exists())
            with self.assertRaises(ValueError):
                write_schematic(USB, baseline, baseline, USB)

    def test_hierarchy_and_refusal_without_partial_outputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            root, child = folder / "top.SchDoc", folder / "sub/serial.SchDoc"
            child.parent.mkdir()
            shutil.copyfile(USB, child)
            parent_sheet(root, "sub\\serial.SchDoc")
            self.assertEqual(discover_sheets(root), [root, child])
            self.assertEqual(select_root([child, root]), root)
            target = folder / "native/serial-port.kicad_sch"
            project = folder / "assembly.PrjPcb"
            project.write_text('[Design]\nHierarchyMode=2\n[Document1]\nDocumentPath=top.SchDoc\n'
                               '[Document2]\nDocumentPath="sub\\serial.SchDoc"\n[ProjectVariant1]\nDescription=配置 A\n',
                               encoding="utf-16")
            report = import_schematic(root, target, sheets=[root, child], project=project)
            self.assertEqual((report["sheet_instances"], report["components"]), (2, 18))
            self.assertEqual(report["variants_not_projected"], ["配置 A"])
            self.assertTrue((target.parent / "serial.kicad_sch").is_file())
            with self.assertRaisesRegex(ValueError, "single root"):
                select_root([USB, CHIBI])
            with self.assertRaisesRegex(ValueError, "Missing Altium sheet"):
                select_root([root])
            parent_sheet(child, "../top.SchDoc")
            with self.assertRaisesRegex(ValueError, "cycle"):
                discover_sheets(root)


if __name__ == "__main__":
    unittest.main()
