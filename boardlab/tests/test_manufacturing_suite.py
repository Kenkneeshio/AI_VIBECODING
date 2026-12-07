import copy
import hashlib
import json
from pathlib import Path
import re
import shutil
import tempfile
import unittest

try:
    import pcbnew
except ImportError:
    pcbnew = None

from dfm_suite import apply_dfm_fixes, run_dfm
from dft_suite import _assignment, apply_dft_fixes, run_dft

FIXTURE = Path(__file__).resolve().parents[1]/"examples/manufacturing"
PROFILE = json.loads((FIXTURE/"boardlab.json").read_text())["analyses"]


@unittest.skipUnless(pcbnew,"requires KiCad Python and CLI")
class Manufacturing(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        shutil.copytree(FIXTURE,self.root/"source")
        self.board = self.root/"source/assembly.kicad_pcb"
        self.dfm, self.dft = copy.deepcopy(PROFILE["dfm"]),copy.deepcopy(PROFILE["dft"])
        self.work = self.root/"reports"

    def test_coupled_repairs_preserve_source_and_parity(self):
        original = hashlib.sha256(self.board.read_bytes()).digest()
        assembly = run_dfm(self.board,self.work/"initial",self.dfm)
        access = run_dft(self.board,self.work/"initial",self.dft)
        self.assertEqual((assembly["status"],access["status"]),("fail","fail"))
        self.assertGreater(assembly["assembly"][0]["imbalance"]["escape_copper_mm2"],0.7)
        self.assertEqual(access["missing_nets"],["AGND","DGND"])
        self.assertTrue(all(land["exposed_diameter_mm"]<1.2 for land in access["lands"]))
        shutil.copytree(self.board.parent,self.root/"first")
        first = self.root/"first"/self.board.name
        corrected = apply_dfm_fixes(self.board,first,self.work,self.dfm)
        self.assertEqual(corrected["status"],"pass",corrected)
        final = self.root/"final"/self.board.name
        probed = apply_dft_fixes(first,final,self.work,self.dft)
        self.assertEqual(probed["status"],"pass",probed)
        self.assertEqual(probed["parity"],"checked")
        self.assertEqual(probed["new_findings"],0)
        self.assertEqual(run_dfm(final,self.work/"final",self.dfm)["status"],"pass")
        res = run_dft(final,self.work/"final",self.dft)
        self.assertEqual(res["status"],"pass",res)
        self.assertEqual({p["pad"] for p in res["selected"]},{"TP901.1","TP902.1"})
        self.assertEqual(hashlib.sha256(self.board.read_bytes()).digest(),original)

    def test_native_fabrication_floors(self):
        source = self.board.read_text()
        via = '(via (at 104 88) (size 0.40) (drill 0.24) (layers "F.Cu" "B.Cu") (net 1) (uuid "74221dca-21cc-4928-aa45-000fe5d37005"))'
        self.board.write_text(source.replace("(embedded_fonts no)\n)",via+"\n\t(embedded_fonts no)\n)"))
        del self.dfm["tombstone"]
        self.dfm.update(min_track_mm=0.4,min_space_mm=1.5)
        result = run_dfm(self.board,self.work,self.dfm)
        self.assertEqual(result["status"],"fail",result)
        self.assertTrue({"track_width","clearance","annular_width","drill_out_of_range"} <= {f["type"] for f in result["findings"]})

    def test_locked_escape_and_unapproved_sites(self):
        self.dfm["tombstone"]["repair_refs"] = []
        out = self.root/"modified.kicad_pcb"
        self.assertEqual(apply_dfm_fixes(self.board,out,self.work,self.dfm)["status"],"skipped")
        self.dft["repairs"] = [dict(self.dft["repairs"][0], x_mm=20, y_mm=20)]
        self.assertEqual(apply_dft_fixes(self.board,out,self.work,self.dft)["status"],"skipped")
        self.assertFalse(out.exists())
        self.assertEqual(apply_dfm_fixes(self.board,self.board,self.work,self.dfm)["status"],"error")

    def test_board_only_partial_repair_and_pitch(self):
        self.board.with_suffix(".kicad_sch").unlink()
        self.dft["repairs"].pop()
        out = self.root/"partial.kicad_pcb"
        accepted = apply_dft_fixes(self.board,out,self.work,self.dft)
        self.assertEqual(accepted["status"],"pass",accepted)
        self.assertIn("deferred",accepted["parity"])
        self.assertEqual(accepted["after_findings"],1)
        self.dft.update(min_land_mm=0.9,min_pitch_mm=100)
        res = run_dft(out,self.work,self.dft)
        self.assertEqual(res["status"],"fail")
        self.assertEqual(len(res["missing_nets"]),1)

    def test_rejected_testpoint_retries_the_alternate_site(self):
        conflict = dict(self.dft["repairs"][0],reference="TP900",x_mm=104,y_mm=85)
        self.dft["repairs"].insert(0,conflict)
        target = self.root/"alternate.kicad_pcb"
        result = apply_dft_fixes(self.board,target,self.work,self.dft)
        self.assertEqual(result["status"],"pass",result)
        self.assertGreaterEqual(len(result["trials"]),2,result)
        self.assertGreater(result["trials"][0]["new_findings"],0)
        self.assertEqual({c["reference"] for c in result["changes"]},{"TP901","TP902"})

    def test_missing_mask_and_open_pad_do_not_count(self):
        self.dft["min_land_mm"] = .9
        self.assertEqual(run_dft(self.board,self.work,self.dft)["status"],"pass")
        source = self.board.read_text()
        segments = re.sub(r"^\t\(segment\n.*?^\t\)\n",
                          lambda m:"" if "(net 1)" in m[0] else m[0],source,flags=re.S|re.M)
        self.board.write_text(segments)
        disconnected = run_dft(self.board,self.work,self.dft)
        self.assertEqual(disconnected["missing_nets"],["AGND"])
        self.assertTrue(any("continuous copper" in reason for land in disconnected["lands"] for reason in land["reasons"]))
        self.board.write_text(source.replace('(layers "F.Cu" "F.Mask")','(layers "F.Cu")'))
        no_mask = run_dft(self.board,self.work,self.dft)
        self.assertEqual(no_mask["status"],"fail",no_mask)
        self.assertTrue(any("mask opening" in reason for land in no_mask["lands"] for reason in land["reasons"]))

    def test_pitch_search_can_reassign_candidates(self):
        def land(net,x): return dict(net=net,xy_mm=(x,0),reasons=[])
        result = _assignment(["A","B"],[land("A",1),land("A",8),land("B",0),land("B",2)],2.5)
        self.assertEqual(len(result),2)
