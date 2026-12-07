import copy
import json
import math
from pathlib import Path
import re
import tempfile
import unittest

try:
    import pcbnew
except ImportError:
    pcbnew = None

from ground_loop_suite import run_ground_loop

EXAMPLE = Path(__file__).resolve().parents[1]/"examples/split-ground"
BOARD = EXAMPLE/"split-ground.kicad_pcb"
CONFIG = json.loads((EXAMPLE/"boardlab.json").read_text())["analyses"]["ground_loop"]


@unittest.skipUnless(pcbnew, "requires KiCad Python")
class GroundLoop(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.cfg = copy.deepcopy(CONFIG)

    def measure(self, board=BOARD):
        return run_ground_loop(board, self.folder, self.cfg)

    def test_split_ground_phasor_and_contact_voltage(self):
        res = self.measure()
        self.assertEqual(res["status"], "pass", res["detail"])
        self.assertEqual(len(res["cycles"]), 1)
        for case in res["samples"]:
            hz = case["hz"]
            current = 0.020 / complex(0.200, 2*math.pi*hz*1.042e-6)
            measured = case["branches"][0]
            self.assertAlmostEqual(current.real, measured["real_a"], places=9)
            self.assertAlmostEqual(current.imag, measured["imag_a"], places=9)
            mv = 1000*current*complex(0.020, 2*math.pi*hz*2e-9)
            probe = case["voltage_probes"][0]
            self.assertAlmostEqual(mv.real, probe["real_mv"], places=8)
            self.assertAlmostEqual(mv.imag, probe["imag_mv"], places=8)
            self.assertAlmostEqual(3 - abs(mv), probe["margin_mv"], places=8)
        for fname in ("ground-loop-curves.json","ground-voltage-curves.json"):
            plot = json.loads((self.folder/fname).read_text())
            self.assertEqual(plot["series"][0]["x"], CONFIG["frequencies_hz"])
            self.assertEqual(len(plot["series"][0]["y"]), 3)

    def test_open_return_and_zero_excitation(self):
        self.cfg["nodes"].append({"id":"loose","external":"Disconnected side of instrument cable"})
        self.cfg["branches"][-1]["to"] = "loose"
        open_result = self.measure()
        self.assertEqual(open_result["status"], "pass", open_result["detail"])
        self.assertEqual(open_result["cycles"], [])
        self.assertEqual(open_result["worst"]["magnitude_a"], 0)
        for sample in open_result["samples"]:
            self.assertLess(max(b["magnitude_a"] for b in sample["branches"]),1e-12)
        self.cfg = copy.deepcopy(CONFIG)
        self.cfg["branches"][-1].update(drive_v_rms=0, drive_v_dc=0)
        zero = self.measure()
        self.assertEqual(zero["status"], "pass", zero["detail"])
        self.assertEqual(len(zero["cycles"]), 1)
        self.assertEqual(zero["worst"]["magnitude_a"], 0)

    def test_independent_thresholds_and_missing_contacts(self):
        self.cfg["max_circulating_a_rms"] = 0.08
        self.assertEqual(self.measure()["status"], "fail")
        self.cfg["max_circulating_a_rms"] = 0.12
        self.cfg["voltage_probes"][0]["max_diff_mv"] = 1.5
        res = self.measure()
        self.assertEqual(res["status"], "fail", res["detail"])
        self.assertEqual(res["voltage_limit_failures"], ["ground_link"])
        self.cfg["nodes"][0]["net"] = "DGND"
        self.assertEqual(self.measure()["status"], "error")

    def test_reject_ordinary_copper_mesh_and_disconnected_copper(self):
        self.cfg["branches"].append({**self.cfg["branches"][0], "id":"duplicate_foil"})
        res = self.measure()
        self.assertEqual(res["status"], "error",res["detail"])
        self.assertIn("same-net copper mesh", res["detail"])
        self.cfg["branches"].pop()
        broken = self.folder/"broken.kicad_pcb"
        original = BOARD.read_text(encoding="utf-8")
        source = re.sub(r"^\t\(segment\n.*?^\t\)\n",
                        lambda m: "" if "(net 1)" in m[0] else m[0], original, flags=re.M | re.S)
        self.assertNotEqual(source, original)
        broken.write_text(source,encoding="utf-8")
        res = self.measure(broken)
        self.assertEqual(res["status"], "error", res["detail"])
        self.assertIn("same-net board copper", res["detail"])

    def test_overlapping_loops_and_floating_voltage_probe(self):
        self.cfg["branches"].append({"id":"second_cable","from":"analog","to":"digital","kind":"cable",
                                     "resistance_ohm":0.1,"inductance_h":0})
        res = self.measure()
        self.assertEqual(len(res["cycles"]), 2, res["detail"])
        for sample in res["samples"]:
            self.assertLess(sample["kvl_residual_v"], 1e-12)
            self.assertLess(sample["kcl_residual_a"], 1e-12)
        self.cfg["nodes"].extend([{"id":"floating1","external":"Isolated stud 1"},
                                  {"id":"floating2","external":"Isolated stud 2"}])
        self.cfg["branches"].append({"id":"jumper2","from":"floating1","to":"floating2","kind":"cable",
                                     "resistance_ohm":0.1,"inductance_h":0})
        self.cfg["voltage_probes"].append({"id":"invalid","positive":"analog","negative":"floating2"})
        res = self.measure()
        self.assertEqual(res["status"],"error")
        self.assertIn("floating components",res["detail"])

    def test_etched_tie_requires_a_real_bridge(self):
        source = BOARD.read_text(encoding="utf-8")
        self.assertEqual(source.count("(attr smd)"), 1)
        declared = source.replace("(attr smd)", '(attr smd)\n\t\t(net_tie_pad_groups "1,2")')
        self.cfg["branches"][1]["kind"] = "net_tie"
        self.cfg["branches"][1].pop("component_ref")
        target = self.folder/"tie.kicad_pcb"
        target.write_text(declared, encoding="utf-8")
        res = self.measure(target)
        self.assertEqual(res["status"],"error",res["detail"])
        self.assertIn("copper bridge",res["detail"])
        artwork = ('(fp_line (start -0.9125 0) (end 0.9125 0) '
                   '(stroke (width 0.3) (type default)) (layer "F.Cu") '
                   '(uuid "d6bae8a7-4188-44e5-a455-08c65690579a"))')
        target.write_text(declared.replace('(net_tie_pad_groups "1,2")',
                          '(net_tie_pad_groups "1,2")\n\t\t' + artwork),encoding="utf-8")
        res = self.measure(target)
        self.assertEqual(res["status"],"pass",res["detail"])
