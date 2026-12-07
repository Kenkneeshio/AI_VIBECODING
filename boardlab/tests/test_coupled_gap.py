import json
from pathlib import Path
import shutil
import tempfile
import unittest

from coupled_gap import apply_coupled_gap


class PairGapTests(unittest.TestCase):
    def test_native_wider_gap_preserves_width_and_endpoints(self):
        try:
            import pcbnew
        except ImportError:
            self.skipTest("KiCad Python required")
        project=Path(__file__).resolve().parents[1]/"examples/interference"
        config=json.loads((project/"boardlab.json").read_text(encoding="utf-8"))["analyses"]["crosstalk"]
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"interference.kicad_pcb"
            shutil.copy2(project/path.name,path)
            shutil.copy2(project/"interference.kicad_pro",path.with_suffix(".kicad_pro"))
            result=apply_coupled_gap(path,config,.65)
            self.assertEqual(result["status"],"pass",result)
            self.assertAlmostEqual(result["section"]["gap_mm"],.65,places=5)
            self.assertAlmostEqual(result["section"]["width_mm"],result["edit"]["preserved_width_mm"],places=5)
            self.assertEqual(result["drc"]["new_violations"],0)
            saved=path.read_bytes()
            self.assertEqual(apply_coupled_gap(path,config,50)["status"],"error")
            self.assertEqual(path.read_bytes(),saved)
