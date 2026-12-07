import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

import altium_project as project
import worker_process


ROOT=Path(__file__).resolve().parents[1]
CH340=ROOT/"examples/altium/ch340g/USB_Serial_CH340G.PrjPcb"


class AltiumProjectTests(unittest.TestCase):
    def test_manifest_preserves_relative_tree_and_records_missing_libraries(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            design=root/"design"
            common=root/"common"
            design.mkdir()
            common.mkdir()
            manifest=design/"controller.PrjPcb"
            board=design/"controller.PcbDoc"
            board.write_bytes(b"board")
            (common/"power.SchDoc").write_bytes(b"sheet")
            links="\r\n".join(["[Document1]","DocumentPath=controller.PcbDoc",
                                 "[Document2]",r"DocumentPath=..\common\power.SchDoc",
                                 "[Document3]","DocumentPath=obsolete.SchLib"])
            manifest.write_bytes(links.encode("utf-16"))
            evidence={"files":[],"unavailable_references":[]}
            out=root/"snapshot"
            docs=project._snapshot(manifest,out,evidence)
            self.assertEqual((out/evidence["entry"]).read_bytes(),manifest.read_bytes())
            self.assertEqual(set(docs),{out/"design/controller.PcbDoc",out/"common/power.SchDoc"})
            self.assertEqual(evidence["unavailable_references"],["obsolete.SchLib"])
            self.assertEqual(project._pick(docs,"../common/power.SchDoc",out/"design","root_sheet"),out/"common/power.SchDoc")

    def test_ambiguous_board_requires_selection(self):
        root=Path("project")
        boards=[root/"fix"/"design.PcbDoc",root/"layout"/"design.PcbDoc"]
        with self.assertRaisesRegex(ValueError,"Multiple PCB"):
            project._pick(boards,None,root,"board")
        with self.assertRaisesRegex(ValueError,"one listed document"):
            project._pick(boards,"design.PcbDoc",root,"board")
        self.assertEqual(project._pick(boards,"layout/design.PcbDoc",root,"board"),boards[1])

    def test_native_package_publication_is_atomic(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            run=Path(tmp)
            src=run/"altium-source"
            base=run/"baseline"
            edited=run/"edits"
            for folder in (src,base,edited):folder.mkdir()
            for name in ("unit.PrjPcb","unit.PcbDoc","unit.SchDoc"):
                (src/name).write_text("native input")
            for name in ("unit.kicad_pcb","unit.kicad_sch"):
                (base/name).write_text("before")
                (edited/name).write_text("requested edit")
            inventory={"source":"unit.PrjPcb","entry":"unit.PrjPcb","board_source":"unit.PcbDoc",
                       "schematic_source":"unit.SchDoc","files":[{"staged":p.name,"sha256":project.digest(p)} for p in src.iterdir()],
                       "converted_sha256":{p.name:project.digest(p) for p in base.iterdir()}}
            (run/"report.json").write_text(json.dumps({"status":"needs_review","selected":"baseline/unit.kicad_pcb","altium":inventory}))
            def board_writer(original,before,after,output):
                output.write_text("verified copper")
                return {"verified":True}
            output=run/"native"
            with patch("altium_writeback.write_pcb",side_effect=board_writer) as board, \
                 patch("altium_schematic.write_schematic",side_effect=ValueError("Unsupported schematic edit")):
                with self.assertRaisesRegex(ValueError,"Unsupported schematic edit"):
                    project.write_selected(run,output,pcb=edited/"unit.kicad_pcb",schematic=edited/"unit.kicad_sch")
                board.assert_called_once()
                self.assertFalse(output.exists())
                self.assertEqual((src/"unit.PcbDoc").read_text(),"native input")
                (src/"unit.PcbDoc").write_text("edited after snapshot")
                with self.assertRaisesRegex(ValueError,"Archived source changed"):
                    project.write_selected(run,output,pcb=edited/"unit.kicad_pcb")
                board.assert_called_once()
                self.assertFalse(output.exists())

    def test_native_width_optimization_preserves_sources_and_verifies_the_new_project(self):
        def sha(file):return hashlib.sha256(file.read_bytes()).hexdigest()
        files=[CH340,CH340.with_suffix(".PcbDoc"),CH340.with_suffix(".SchDoc")]
        original={f.name:sha(f) for f in files}
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp)/"analysis"
            child=worker_process.run([sys.executable,str(ROOT/"boardlab.py"),str(CH340),"--config",
                                     str(ROOT/"examples/altium/ch340g-width.json"),"--out",str(out)],
                                     capture_output=True,text=True,errors="replace",timeout=200)
            report=json.loads((out/"report.json").read_text(encoding="utf-8"))
            self.assertIn(child.returncode,(0,2))
            proof=report["altium"].get("write_back",{})
            self.assertEqual(proof.get("status"),"verified",proof)
            native=out/report["selected_altium"]
            self.assertTrue(native.is_file())
            self.assertEqual(original,{f.name:sha(f) for f in files})
            self.assertEqual(sha(native),original[CH340.name])
            self.assertEqual(sha(native.with_suffix(".SchDoc")),original[CH340.with_suffix(".SchDoc").name])
            self.assertNotEqual(sha(native.with_suffix(".PcbDoc")),original[CH340.with_suffix(".PcbDoc").name])
            winner=next(c for c in report["candidates"] if c["board"]==report["selected"])
            self.assertEqual(winner["goals"]["max_dc_drop_v"]["status"],"pass")
            self.assertEqual(winner["drc"]["open_connections"],0)
            self.assertTrue((out/"viewer.html").is_file())
