"""Regression tests for the circuit solver and actual KiCad trace-graph extraction.

Run with KiCad's Python via python -m unittest discover -s tests -p test_sim_suite.py
"""
import math
from pathlib import Path
import tempfile
import unittest

import sim_suite

try:
    import pcbnew
except ImportError:
    pcbnew = None


DEMO = Path(__file__).resolve().parents[1] / "examples" / "demo"


class AnalysisTests(unittest.TestCase):
    @unittest.skipUnless(pcbnew is not None, "requires KiCad Python")
    def test_branched_dc_routed_geometry(self):
        board = pcbnew.LoadBoard(str(DEMO / "demo.kicad_pcb"))
        pads = {f"{fp.GetReference()}.{p.GetNumber()}":p for fp in board.GetFootprints()
                for p in fp.Pads() if p.GetNetname() == "OUT"}
        joint = pcbnew.VECTOR2I(pcbnew.FromMM(106),pcbnew.FromMM(100.54))
        tracks = []
        for pad in pads.values():
            track = pcbnew.PCB_TRACK(board)
            track.SetNet(pad.GetNet())
            track.SetStart(pad.GetPosition())
            track.SetEnd(joint)
            track.SetLayer(pcbnew.F_Cu)
            track.SetWidth(pcbnew.FromMM(0.5))
            board.Add(track)
            tracks.append(track)
        rail = dict(net="OUT",source_pad="J1.2",loads_a={"C1.1":0.25,"R1.2":0.5},
                    max_drop_v=0.1)
        result = sim_suite._trace_dc(board,pcbnew,rail,tracks,set(),35)
        common_drop = .75 * .01724 * 4 / (35 * .5)
        self.assertTrue(result["passed"])
        for name, amps in rail["loads_a"].items():
            pos = pads[name].GetPosition()
            length = math.hypot(pos.x-joint.x, pos.y-joint.y) / 1e6
            expected = common_drop + amps * .01724 * length / (35 * .5)
            self.assertAlmostEqual(result["load_drop_v"][name],expected,places=9)
        power = sum(amp * result["load_drop_v"][name] for name,amp in rail["loads_a"].items())
        self.assertAlmostEqual(result["total_joule_w"],power)
        with self.assertRaisesRegex(ValueError,"plane solver"):
            sim_suite._trace_dc(board,pcbnew,rail,tracks,{"OUT"},35)

    def test_schematic_response(self):
        if not sim_suite._kicad_cli({}):
            self.skipTest("Requires KiCad and ngspice")
        with tempfile.TemporaryDirectory() as out:
            check = sim_suite.run_analyses(None,DEMO / "demo.kicad_sch",out)[1]
            if check["status"] == "skipped":
                self.skipTest(check["detail"])
            self.assertEqual(check["status"],"pass",check)
            self.assertEqual(check["source"],"KiCad schematic export")
            self.assertEqual(check["vectors"]["out"]["points"],121)
            for freq, key in ((10,"max"),(1e5,"min")):
                expected = 1 / math.sqrt(1 + (2 * math.pi * freq * .0001)**2)
                self.assertAlmostEqual(check["vectors"]["out"][key],expected,places=9)

    def test_pdn_limit_failure(self):
        with tempfile.TemporaryDirectory() as out:
            model = dict(source_r_ohm=.01,source_l_h=1e-9,target_ohm=.001,
                         capacitors=[dict(c_f=1e-6,esr_ohm=.02,esl_h=1e-9)])
            result = sim_suite._pdn(dict(folder=out,backend="cpu",model=model))
            self.assertEqual(result["status"],"fail")
            self.assertTrue(Path(result["curves"]).is_file())
