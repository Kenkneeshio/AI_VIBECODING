"""Exercise partial-design and bounded-search status through the normal BoardLab CLI."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

import worker_process


ROOT = Path(__file__).resolve().parents[1]


class DesignStageTests(unittest.TestCase):
    def profile_run(self, directory, design, profile):
        config = directory/"profile.json"
        output = directory/"results"
        config.write_text(json.dumps(profile),encoding="utf-8")
        result = worker_process.run([sys.executable,str(ROOT/"boardlab.py"),str(design),"--config",
                                     str(config),"--out",str(output)],capture_output=True,text=True)
        self.assertTrue((output/"report.json").is_file(),result.stderr)
        return result.returncode,json.loads((output/"report.json").read_text(encoding="utf-8"))

    def test_unrouted_placement_defers_copper_only_gates(self):
        thermal = json.loads((ROOT/"examples/optimization/thermal-coupling.json").read_text())["analyses"]["thermal"]
        thermal.update(net="VIN",source_pad="J1.1",load_pad="R1.1")
        config = dict(stage="placement",required=["layout","thermal"],analyses={"spice":False,"thermal":thermal},
                      optimizer={"goals":{"max_rise_c":5}})
        with tempfile.TemporaryDirectory() as tmp:
            code,report = self.profile_run(Path(tmp),ROOT/"examples/voltage-divider.json",config)
        self.assertEqual((code,report["status"]),(0,"stage_passed"),report.get("error"))
        self.assertEqual(report["candidates"][0]["length_mm"],0)
        self.assertGreater(report["candidates"][0]["drc"]["open_connections"],0)
        self.assertTrue({"layout","thermal","objective max_rise_c","route completion"} <= set(report["deferred"]))

    def test_iteration_limit_preserves_input_and_reports_unmet_goal(self):
        board = ROOT/"examples/precompliance/characterization.kicad_pcb"
        before = hashlib.sha256(board.read_bytes()).digest()
        config = json.loads((ROOT/"examples/optimization/routed-placement.json").read_text())
        config["optimizer"] = {"max_iterations":1,"goals":{"max_pin_span_mm":50}}
        with tempfile.TemporaryDirectory() as tmp:
            code,report = self.profile_run(Path(tmp),board,config)
        self.assertEqual((code,report["status"]),(2,"needs_review"),report.get("error"))
        self.assertEqual(report["optimization"]["stop_reason"],"iteration_limit")
        self.assertEqual(report["optimization"]["goals"]["max_pin_span_mm"]["status"],"fail")
        self.assertEqual(len(report["optimization"]["iterations"]),1)
        self.assertEqual(before,hashlib.sha256(board.read_bytes()).digest())
