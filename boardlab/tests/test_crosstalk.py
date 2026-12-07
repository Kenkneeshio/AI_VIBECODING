"""Native atlc and ngspice acceptance and two analytically soluble limits."""
import json
import math
from pathlib import Path
import shutil
import tempfile
import unittest

from crosstalk_suite import _parameters, _transient, analyze_crosstalk
from emi_suite import electrical_runtime


BASE=Path(__file__).resolve().parents[1]
BOARD=BASE/"examples/precompliance/characterization.kicad_pcb"
PROFILES=BASE/"examples/crosstalk"


class CrosstalkTests(unittest.TestCase):
    def bench(self,even_z,odd_z,even_ps,odd_ps,r):
        params=_parameters(dict(aggressor="a",victim="b",rise_time_ps=10.,source_ohm=r,
                                load_ohm=r,victim_near_ohm=r,victim_far_ohm=r))[1]
        modes=dict(even=dict(impedance_ohm=even_z,delay_s=even_ps*1e-12),
                   odd=dict(impedance_ohm=odd_z,delay_s=odd_ps*1e-12))
        exe=shutil.which("ngspice") or electrical_runtime()/"Qucs-S/bin/ngspice_con.exe"
        with tempfile.TemporaryDirectory() as folder:
            return _transient(exe,Path(folder),modes,params)

    def test_equal_modes_cancel_at_both_victim_ports(self):
        result=self.bench(50.,50.,80.,80.,50.)
        self.assertLess(result["next"]["peak_mv"],1e-6)
        self.assertLess(result["fext"]["peak_mv"],1e-6)
        self.assertAlmostEqual(result["aggressor_final_v"],.5,places=6)

    def test_known_even_odd_velocity_split_gives_far_end_pulse(self):
        # Independent matched modes each receive 0.25 V. For a 20 ps skew and
        # 10 ps ramp, the first arriving mode produces a 0.25 V far-end pulse.
        result=self.bench(50.,50.,80.,100.,50.)
        self.assertLess(result["next"]["peak_mv"],1e-6)
        self.assertAlmostEqual(result["fext"]["peak_mv"],250.,places=4)
        self.assertAlmostEqual(result["fext"]["db_re_source_step"],20*math.log10(.25),places=5)

    def test_known_near_end_divider_and_far_end_cancellation(self):
        # Geometric-mean terminations give equal-magnitude opposite reflections.
        # With equal delay the two through transfers cancel on the victim.
        r=math.sqrt(60.*40.)
        result=self.bench(60.,40.,80.,80.,r)
        expect=500.*(60./(60.+r)-40./(40.+r))
        self.assertAlmostEqual(result["next"]["peak_mv"],expect,places=4)
        self.assertLess(result["fext"]["peak_mv"],1e-6)

    def test_actual_saved_copper_thresholds_and_probe_direction(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            good=json.loads((PROFILES/"profile.json").read_text())
            bad=json.loads((PROFILES/"tight-limits.json").read_text())
            r=analyze_crosstalk(BOARD,folder/"pass",good)
            self.assertEqual(r["status"],"pass",r)
            self.assertEqual(r["ports"]["DP"]["near"]["anchor"],"J1.1")
            self.assertEqual(r["ports"]["DN"]["far"]["anchor"],"J2.2")
            self.assertAlmostEqual(r["section"]["gap_mm"],.84,places=5)
            self.assertAlmostEqual(r["section"]["uniform_length_mm"],19.8,places=5)
            plot=json.loads((folder/"pass"/r["artifacts"]["curves"]).read_text())
            self.assertEqual(plot["x_label"],"Time (ps)")
            self.assertEqual(plot["y_label"],"Victim voltage (mV)")
            self.assertAlmostEqual(max(map(abs,plot["series"][0]["y"])),r["checks"]["next"]["peak_mv"],places=6)
            for key in ("next","fext"):
                self.assertGreater(r["checks"][key]["peak_mv"],.5)
                self.assertGreater(r["checks"][key]["guarded_margin_mv"],0)
            reverse=analyze_crosstalk(BOARD,folder/"fail",{**bad,"source_pad":"J2.1"})
            self.assertEqual(reverse["status"],"fail",reverse)
            self.assertEqual(reverse["ports"]["DN"]["near"]["anchor"],"J2.2")
            self.assertAlmostEqual(r["checks"]["fext"]["peak_mv"],reverse["checks"]["fext"]["peak_mv"],places=5)
            unknown=analyze_crosstalk(BOARD,folder/"bad-port",{**good,"source_pad":"TP1.1"})
            self.assertEqual(unknown["status"],"error")
            self.assertIn("aggressor terminals",unknown["detail"])
            same=analyze_crosstalk(BOARD,folder/"same-net",{**good,"victim":"DP"})
            self.assertEqual(same["status"],"error")


if __name__=="__main__":
    unittest.main()
