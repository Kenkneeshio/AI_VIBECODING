"""Four-terminal foil and signed ngspice check with physically separate current and sense pads."""
import json
import math
from pathlib import Path
import tempfile
import unittest

from ground_noise_suite import resolve_return_resistances,run_ground_noise

ROOT=Path(__file__).resolve().parents[1]
EXAMPLE=ROOT/"examples/ground-noise"


class GroundTransferTests(unittest.TestCase):
    def test_foil_dc_signed_ac_and_limits(self):
        config=json.loads((EXAMPLE/"fixture.json").read_text(encoding="utf-8"))
        board=EXAMPLE/"kelvin.kicad_pcb"
        expected=1.724e-5*17.8/(2*.035)
        with tempfile.TemporaryDirectory() as tmp:
            good=run_ground_noise(board,Path(tmp)/"forward",config)
            self.assertEqual(good["status"],"pass",good)
            self.assertAlmostEqual(good["dc"]["transfer_ohm"],expected,places=10)
            self.assertGreater(good["dc"]["driving_point_ohm"],expected)
            cfg=dict(nodes=[dict(id="a",net="GND",pad="K1.1"),dict(id="b",net="GND",pad="K2.1")],
                     branches=[{"id":"foil","kind":"board_return","from":"b","to":"a","resistance_from_ground_noise":True}])
            resolved,evidence=resolve_return_resistances(cfg,good,board)
            self.assertEqual(resolved["branches"][0]["resistance_ohm"],good["dc"]["driving_point_ohm"])
            self.assertTrue(cfg["branches"][0]["resistance_from_ground_noise"])
            self.assertEqual(evidence[0]["board_sha256"],good["board_sha256"])
            cfg["nodes"][0]["pad"]="K3.1"
            with self.assertRaisesRegex(ValueError,"current pads"):
                resolve_return_resistances(cfg,good,board)
            cfg["nodes"][0].update(pad="K1.1",net="AGND")
            with self.assertRaisesRegex(ValueError,"pads and net"):
                resolve_return_resistances(cfg,good,board)
            with self.assertRaisesRegex(ValueError,"another PCB revision"):
                resolve_return_resistances(cfg,good,EXAMPLE/"fixture.json")
            for row in good["bounce"]["lines"]:
                imag=2*math.pi*row["hz"]*config["bounce"]["inductance_h"]
                self.assertAlmostEqual(row["transfer_imag_ohm"],imag,places=11)
                self.assertAlmostEqual(row["transfer_real_ohm"],expected,places=10)
                self.assertAlmostEqual(row["noise_mv_rms"],row["current_rms_a"]*abs(complex(expected,imag))*1000,places=8)
            config["probe_plus"],config["probe_minus"]=config["probe_minus"],config["probe_plus"]
            config["bounce"]["inductance_h"]*=-1
            config["max_dc_mv"]=1
            config["bounce"]["lines"][-1]["limit_mv"]=2
            failed=run_ground_noise(board,Path(tmp)/"reverse",config)
            self.assertEqual(failed["status"],"fail",failed)
            self.assertAlmostEqual(failed["dc"]["transfer_ohm"],-expected,places=10)
            self.assertFalse(failed["dc"]["pass_both"])
            self.assertFalse(failed["bounce"]["lines"][-1]["pass_both"])
            self.assertLess(failed["bounce"]["lines"][-1]["transfer_imag_ohm"],0)
            config["probe_plus"]=config["source_pad"]
            invalid=run_ground_noise(board,Path(tmp)/"duplicate",config)
            self.assertEqual(invalid["status"],"error",invalid)
            self.assertIn("Four distinct",invalid["detail"])
