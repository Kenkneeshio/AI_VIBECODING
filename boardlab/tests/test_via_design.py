"""Native saved fills, actual pad styles, via roles, safe variant replacement and rollback."""
import copy
import json
from pathlib import Path
import re
import shutil
import tempfile
import unittest

from via_suite import apply_via_design,check_via_design


ROOT=Path(__file__).resolve().parents[1]
EXAMPLE=ROOT/"examples/via-design"


class ViaDesignTests(unittest.TestCase):
    def setUp(self):
        try:
            import pcbnew
        except ImportError:
            self.skipTest("Requires KiCad Python")
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir=Path(tmp.name)
        self.board=self.dir/"coupon.kicad_pcb"
        shutil.copy2(EXAMPLE/self.board.name,self.board)
        shutil.copy2(EXAMPLE/"coupon.kicad_pro",self.board.with_suffix(".kicad_pro"))
        self.config=json.loads((EXAMPLE/"fixture.json").read_text(encoding="utf-8"))

    def test_native_connections_arrays_variants_and_drc_rollback(self):
        baseline=check_via_design(self.board,self.dir/"baseline",self.config)
        self.assertEqual(baseline["status"],"fail",baseline)
        self.assertEqual(baseline["counts"]["DATA"]["signal_transition"],2)
        first=apply_via_design(self.board,self.config)
        self.assertEqual(first["status"],"pass",first)
        self.assertEqual(first["connections"][0]["sampled_spokes"],4)
        for array in first["arrays"]:
            self.assertTrue(all(c["reaches_reference"] for row in array["sites"] for c in row["contacts"].values()))
        dense=apply_via_design(self.board,self.config,variant="dense")
        self.assertEqual(dense["status"],"pass",dense)
        self.assertEqual(dense["counts"]["GND"]["all"],14)
        self.assertGreater(dense["edit"]["removed_managed_vias"],0)
        repeat=apply_via_design(self.board,self.config,variant="dense")
        self.assertEqual(repeat["status"],"pass",repeat)
        self.assertEqual(repeat["edit"]["added_vias"],0)
        result=check_via_design(self.board,self.dir/"dense",self.config,variant="dense")
        self.assertEqual(result["status"],"pass",result)
        self.assertEqual(result["drc"],dict(errors=0,unconnected=0))
        isolated=dict(pad="EP1.1",net="GND",layer="F.Cu",style="isolated")
        disconnected=apply_via_design(self.board,dict(connections=[isolated]))
        self.assertEqual(disconnected["status"],"pass",disconnected)
        self.assertEqual(disconnected["connections"][0]["contact_fraction"],0)
        solid=dict(pad="EP1.1",net="GND",layer="F.Cu",style="solid")
        connection=apply_via_design(self.board,dict(connections=[solid]))
        self.assertEqual(connection["status"],"pass",connection)
        self.assertGreater(connection["connections"][0]["contact_fraction"],.99)
        previous=self.board.read_bytes()
        fail=copy.deepcopy(self.config)
        fail["limits"][0]["max"]=0
        fail["limits"][0]["min"]=0
        rejected=apply_via_design(self.board,fail)
        self.assertEqual(rejected["status"],"fail",rejected)
        self.assertEqual(self.board.read_bytes(),previous)
        bad=copy.deepcopy(self.config)
        array=bad["arrays"][1]
        array.update(name="bad-manufacturing",rows=1,columns=1,offset_x_mm=3,offset_y_mm=0,
                     min_vias=1,max_vias=1,diameter_mm=.32,drill_mm=.30)
        rejected=apply_via_design(self.board,dict(arrays=[array]))
        self.assertEqual(rejected["status"],"fail",rejected)
        self.assertGreater(rejected["drc"]["new_violations"],0)
        self.assertEqual(self.board.read_bytes(),previous)

    def test_placement_allows_unrelated_unrouted_net(self):
        source=self.board.read_text(encoding="utf-8")
        # This saved fixture has precisely three DATA segments and two DATA vias.
        # Preserve both disconnected DATA pads to create a real placement-stage open.
        def remove_data(item):
            return "" if "(net 2)" in item[0] else item[0]
        open_board=re.sub(r"(?ms)^\t\((?:segment|via)\n.*?^\t\)\n",remove_data,source)
        self.assertEqual(source.count("\n\t(segment")-open_board.count("\n\t(segment"),3)
        self.assertEqual(source.count("\n\t(via")-open_board.count("\n\t(via"),2)
        self.board.write_text(open_board,encoding="utf-8")
        config=copy.deepcopy(self.config)
        config["limits"]=[r for r in config["limits"] if r["net"]=="GND"]
        applied=apply_via_design(self.board,config,stage="placement")
        self.assertEqual(applied["status"],"pass",applied)
        self.assertGreater(applied["drc"]["baseline_unconnected"],0)
        self.assertEqual(applied["drc"]["new_violations"],0)
        self.assertEqual(check_via_design(self.board,self.dir/"p",config,stage="placement")["status"],"pass")
        self.assertEqual(check_via_design(self.board,self.dir/"r",config)["status"],"fail")
