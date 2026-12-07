"""Integration checks for the routed copper FEM, heat balance and current limit search."""
import json
import os
from pathlib import Path
import tempfile
import unittest

from thermal_suite import run_thermal


ROOT = Path(__file__).resolve().parents[1]
BOARD = ROOT / "examples/thermal/neck.kicad_pcb"
CONFIG = json.loads((BOARD.parent / "thermal.json").read_text(encoding="utf-8-sig"))
RUNTIME = ROOT / "tool-data/extra/KiPI"
PRESENT = (Path(os.environ.get("BOARDLAB_KIPI_SOURCE", RUNTIME / "source/KiPI-HEAD")) / "kipi/dc/thermal").is_dir()
PRESENT = PRESENT and Path(os.environ.get("BOARDLAB_KIPI_PYTHON", RUNTIME / "env/Scripts/python.exe")).is_file()


@unittest.skipUnless(PRESENT, "requires the KiPI thermal runtime")
class ThermalAnalysis(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory()
        self.addCleanup(self.work.cleanup)
        self.folder = Path(self.work.name)

    def run_board(self, board=BOARD, **changes):
        return run_thermal(board, self.folder, {**CONFIG, **changes})

    def test_uniform_strip_resistance_and_analytic_mean_temperature(self):
        # Parallel 0.8 mm terminal pad edges sit 23.2 mm apart. The unbranched
        # mesh spans a rectangular 0.8 x 0.035 mm conductor between those pads.
        board = self.folder / "uniform.kicad_pcb"
        source = BOARD.read_text(encoding="utf-8")
        self.assertEqual(source.count("(width 0.25)"), 1)
        board.write_text(source.replace("(width 0.25)", "(width 0.8)"), encoding="utf-8")
        result = self.run_board(board, ambient_c=20, current_a=0.1, capacity_ceiling_a=0.1)
        self.assertEqual(result["status"], "pass", result["detail"])
        point = result["operating"]
        reference = 1.724e-5 * 23.2 / (0.8 * 0.035)
        self.assertLess(abs(point["drop_v"]/0.1/reference - 1), 0.035)
        self.assertAlmostEqual(point["joule_w"], 0.1 * point["drop_v"], places=10)
        self.assertLess(abs(point["joule_w"] - point["heat_rejected_w"]), 1e-10)
        self.assertIsNone(result["capacity_upper_a"])
        # Steady-state energy balance gives the mean temperature on the two faces
        # for uniform film coefficient and negligible coating thermal resistance.
        reference_rise = point["joule_w"] / (2 * 10 * 28e-3 * 8e-3)
        self.assertAlmostEqual(point["mean_face_rise_c"], reference_rise, delta=reference_rise*0.002)

    def test_neck_hotspot_and_capacity_limits(self):
        result = self.run_board()
        self.assertEqual(result["status"], "pass", result["detail"])
        lo, hi = result["capacity_lower_a"], result["capacity_upper_a"]
        self.assertGreater(lo, 1)
        self.assertLessEqual((hi-lo)/hi, 0.01)
        sweep = {case["a"]: case["rise_c"] for case in result["sweep"]}
        self.assertLessEqual(sweep[lo], CONFIG["max_rise_c"])
        self.assertGreater(sweep[hi], CONFIG["max_rise_c"])
        self.assertTrue(result["operating_mesh_agreement"])
        self.assertEqual(result["capacity_grid_basis"], "fine grid only")
        endpoints = result["capacity_endpoint_mesh_comparison"]
        self.assertEqual([p["current_a"] for p in endpoints], [lo, hi])
        for p in endpoints:
            self.assertEqual(p["fine_rise_c"], sweep[p["current_a"]])
            self.assertEqual(p["same_limit_result"], (p["fine_rise_c"] <= CONFIG["max_rise_c"]) ==
                             (p["coarse_rise_c"] <= CONFIG["max_rise_c"]))
        self.assertEqual(list(sweep.values()), sorted(sweep.values()))
        peak = result["operating"]["peak_at"]
        self.assertEqual(peak["layer"], "F.Cu")
        self.assertTrue(110 < peak["x_mm"] < 118)
        self.assertLess(abs(peak["y_mm"]-100), 0.25)
        stress = self.run_board(current_a=1.1*hi)
        self.assertEqual(stress["status"], "fail", stress["detail"])
        self.assertGreater(stress["operating"]["rise_c"], CONFIG["max_rise_c"])
        self.assertTrue(Path(stress["thermal_map"]).is_file())

    def test_mesh_crossing_fails_even_when_fine_grid_passes(self):
        # The 1 A neck coupon has about 7.99 °C rise at 0.125 mm and 8.08 °C at 0.1875 mm.
        result = self.run_board(max_rise_c=8.04, capacity_ceiling_a=1.0)
        self.assertEqual(result["status"], "fail", result["detail"])
        self.assertLess(result["operating"]["rise_c"], result["max_rise_c"])
        self.assertGreater(result["coarser_grid_rise_c"], result["max_rise_c"])
        self.assertFalse(result["operating_mesh_agreement"])
        self.assertIn("grids disagree", result["detail"])
        self.assertEqual(result["capacity_grid_basis"], "fine grid only")
        self.assertFalse(result["capacity_endpoint_mesh_comparison"][0]["same_limit_result"])

    def test_missing_terminal_and_unresolvable_geometry(self):
        bad = self.run_board(source_pad="NONEXISTENT.1")
        self.assertEqual(bad["status"], "error")
        self.assertIn("NONEXISTENT.1", bad["detail"])
        coarse = self.run_board(grid_mm=1)
        self.assertEqual(coarse["status"], "error")
        self.assertIn("minimum track width", coarse["detail"])


if __name__ == "__main__":
    unittest.main()

