import json
from pathlib import Path
import tempfile
import unittest

from sim_suite import _ground_returns


class BoardGroundChecks(unittest.TestCase):
    def test_fitted_link_inventory_and_incomplete_model(self):
        directory=Path(__file__).resolve().parents[1]/"examples"/"split-ground"
        board=directory/"split-ground.kicad_pcb"
        cfg=json.loads((directory/"boardlab.json").read_text())["analyses"]["ground_loop"]
        with tempfile.TemporaryDirectory() as path:
            output=Path(path)
            scan=_ground_returns(board,output,dict(mode="inventory",reference_nets=["AGND","DGND"]),60)
            self.assertEqual(scan["status"],"pass")
            self.assertEqual(scan["bond_scan"]["cycle_rank"],0)
            self.assertEqual([b["ref"] for b in scan["bond_scan"]["bonds"]],["R1"])
            cfg["branches"]=[branch for branch in cfg["branches"] if branch["kind"]!="component"]
            missing=_ground_returns(board,output,cfg,60)
            self.assertEqual(missing["status"],"fail",missing)
            self.assertEqual(missing["unmodeled_bonds"],[scan["bond_scan"]["bonds"][0]["id"]])
