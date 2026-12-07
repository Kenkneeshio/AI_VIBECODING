"""Analytical and real-board regression checks for emitted field and LISN response."""
import json
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from emi_suite import C0, MU0, _field_per_amp, _physical_path, electrical_runtime, run_emi
from em_nf2ff import _solver_stats


ROOT=Path(__file__).resolve().parents[1]


class EmissionsTests(unittest.TestCase):
    def test_installed_cli_runtime_marker(self):
        with tempfile.TemporaryDirectory() as folder:
            installed=Path(folder)
            (installed/"suite-root.txt").write_text(str(ROOT),encoding="utf-8-sig")
            with patch("emi_suite.__file__",str(installed/"emi_suite.py")), patch.dict("os.environ",{},clear=True):
                self.assertEqual(electrical_runtime(),ROOT/"tool-data/electrical-runtime")

    def test_nf2ff_decay_requires_solver_confirmation(self):
        stats=_solver_stats("iteration 50000, simulation finished at maximum timesteps")
        self.assertFalse(stats["energy_converged"])
        text=("simulation size --> 121275 FDTD cells\n"
              "RunFDTD: end-criteria of -45.00dB reached after 23902 timesteps (-50.73dB)")
        self.assertEqual(_solver_stats(text)["cells"],121275)
        self.assertEqual(_solver_stats(text)["residual_db"],-50.73)
        self.assertEqual(_solver_stats(text)["timesteps"],23902)

    def test_saved_and_explicit_bench_stackups(self):
        try:
            import pcbnew
        except ImportError:
            self.skipTest("Physical board stackup parsing requires the KiCad interpreter")
        board=ROOT/"examples/precompliance/characterization.kicad_pcb"
        config=json.loads((ROOT/"examples/emc/nf2ff.json").read_text())
        minimal={"reference_layer":"B.Cu"}
        radiation={"engine":"openems_nf2ff"}
        path,rad,stack=_physical_path(board,minimal,radiation)
        self.assertEqual((path["height_mm"],path["epsilon_r"],path["copper_um"]),(.2,4.2,35))
        self.assertEqual(rad["loss_tangent"],.018)
        self.assertEqual(stack["source"],"Saved KiCad stackup")
        for key,value in [("height_mm",.25),("epsilon_r",4.1),("copper_um",70)]:
            with self.subTest(key=key),self.assertRaisesRegex(ValueError,"disagrees"):
                _physical_path(board,dict(minimal,**{key:value}),radiation)
        with self.assertRaisesRegex(ValueError,"loss tangent disagrees"):
            _physical_path(board,minimal,dict(radiation,loss_tangent=.015))
        with tempfile.TemporaryDirectory() as folder:
            file=Path(folder)/"bench.kicad_pcb"
            mask='(layer "F.Mask" (type "Top Solder Mask"))'
            file.write_text(board.read_text(encoding="utf-8").replace("(stackup","(stackup\n"+mask,1),encoding="utf-8")
            _,_,masked=_physical_path(file,minimal,radiation)
            self.assertTrue(masked["saved_mask_present"])
            self.assertIsNone(masked["saved_mask_thickness_mm"])
            file.write_text("(kicad_pcb (version 20250101))",encoding="utf-8")
            with self.assertRaisesRegex(ValueError,"bench_stackup_source"):
                _physical_path(file,config["path"],config["radiated"])
            supplied=dict(config["path"],bench_stackup_source="Coupon drawing 1A")
            _,_,bench=_physical_path(file,supplied,config["radiated"])
            self.assertEqual(bench["source"],"Explicit bench model: Coupon drawing 1A")

    def test_retarded_field_matches_small_loop_far_field(self):
        # Horizontal wire and its image enclose 2hL. Maximum small-loop |E|
        # for uniform RMS current is eta*k^2*A*I/(4*pi*r).
        f=30e6
        obs=1500
        height=.2
        wire_length=24
        pts=np.array([[0,0],[wire_length,0]])
        E,_,_=_field_per_amp(pts,height,obs,10,[f])[f]
        area=2*height*wire_length*1e-6
        expected=(MU0*C0)*(2*math.pi*f/C0)**2*area/(4*math.pi*obs)
        self.assertLess(abs(E/expected-1),1e-4)

    def test_known_tone_and_limit_crossings(self):
        try:
            import pcbnew
        except ImportError:
            self.skipTest("This integration regression requires the KiCad interpreter")
        cfg=json.loads((ROOT/"examples/emc/precheck.json").read_text())
        board=ROOT/"examples/precompliance/characterization.kicad_pcb"
        with tempfile.TemporaryDirectory() as temp:
            res=run_emi(board,None,Path(temp)/"quiet",cfg)
            self.assertEqual(res["status"],"pass",res)
            self.assertAlmostEqual(res["path_mm"],24)
            lump=res["microstrip"]
            for line in res["conducted"]["lines"]:
                w=2j*math.pi*line["hz"]
                Zfeed=5+w*50e-6
                Zrcv=50+1/(w*.1e-6)
                Ypad=w*lump["shunt_c_f"]/2
                Zload=1/(1/Zfeed+1/Zrcv+Ypad)
                Ztrace=lump["series_r_ohm"]+w*lump["series_l_h"]
                trans=Zload/(1+(1/1000+Ypad)*(Ztrace+Zload))*50/Zrcv
                self.assertAlmostEqual(line["transfer_ohm"],abs(trans),places=7)
            cfg["conducted"]["lines"][1]["current_rms_a"]*=10
            cfg["radiated"]["lines"][-1]["current_rms_a"]*=100
            failed=run_emi(board,None,Path(temp)/"loud",cfg)
            self.assertEqual(failed["status"],"fail",failed)
            for key,ix,expected_delta in [("conducted",1,20),("radiated",-1,40)]:
                row=failed[key]["lines"][ix]
                self.assertLess(row["margin_db"],0)
                self.assertAlmostEqual(res[key]["lines"][ix]["margin_db"]-row["margin_db"],expected_delta)

    def test_passing_fine_mesh_cannot_hide_a_coarse_limit_crossing(self):
        try:
            import pcbnew
        except ImportError:
            self.skipTest("This pipeline regression requires the KiCad interpreter")
        config=json.loads((ROOT/"examples/emc/nf2ff.json").read_text())
        board=ROOT/"examples/precompliance/characterization.kicad_pcb"
        def recorded_meshes(work,path,physical_path,spec,lines,progress):
            meshes=[]
            for delta in (1.,-1.):
                rows=[dict(hz=f,dbuv_m=limit+delta,limit_dbuv_m=limit,margin_db=-delta) for f,amps,limit in lines]
                meshes.append(dict(lines=rows))
            return dict(converged=True,meshes=meshes,lines=meshes[1]["lines"])
        with tempfile.TemporaryDirectory() as folder,patch("em_nf2ff.run_nf2ff",recorded_meshes):
            report=run_emi(board,None,folder,config)
            self.assertEqual(report["status"],"fail",report)
            self.assertFalse(report["radiated"]["limit_agreement"])
            self.assertEqual(report["worst_margin_db"],-1)
