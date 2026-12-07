import json
from pathlib import Path
import sys
import tempfile
import unittest

from emissions_masks import conducted_limit,radiated_limit,resolve_masks
from immunity_suite import run_immunity


class PrecomplianceTests(unittest.TestCase):
    def test_mask_edges_and_distance(self):
        self.assertAlmostEqual(conducted_limit(150000, True),66)
        self.assertAlmostEqual(conducted_limit((150000*500000)**.5,False),51)
        self.assertEqual(conducted_limit(5e6,False),46)
        self.assertEqual(conducted_limit(5e6+1,False),50)
        self.assertAlmostEqual(radiated_limit(88e6),40)
        self.assertGreater(radiated_limit(88e6+1),40)
        with self.assertRaises(ValueError):
            resolve_masks({"radiated":{"mask":"fcc_15_109a_3m","distance_m":10,"lines":[]}})
        with self.assertRaises(ValueError):
            resolve_masks({"conducted":{"mask":"fcc_15_107a_average","port_type":"internal","lines":[]}})

    def test_ngspice_pin_injection_pass_and_fail(self):
        root=Path(__file__).resolve().parents[1]/"examples"/"precompliance"
        board=root/"characterization.kicad_pcb"
        config=json.loads((root/"boardlab.json").read_text())["analyses"]["immunity"]
        cli=Path(sys.executable).with_name("kicad-cli.exe")
        with tempfile.TemporaryDirectory() as tmp:
            for level,expected in ((1,"pass"),(2,"fail")):
                out=Path(tmp)/str(level)
                out.mkdir()
                value=run_immunity(board,board.with_suffix(".kicad_sch"),out,
                                   {**config,"open_circuit_vrms":level},cli,30)
                self.assertEqual(value["status"],expected)
                # Series generator + R1; the source DC block and C1 are in series.
                w=2*3.141592653589793*150000
                expected_v=level/(w*1e-9)/abs(complex(1150,-1/(w*1e-6)-1/(w*1e-9)))
                self.assertAlmostEqual(value["peak_vrms"],expected_v,places=6)
