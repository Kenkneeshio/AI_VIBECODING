"""Real-board geometry, preserved-copper and negative acceptance tests."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import pcbnew as pcb
import route_board as rt


ROOT=Path(__file__).resolve().parents[1]
BOARD=ROOT/"examples/precompliance/characterization.kicad_pcb"
RULES=ROOT/"examples/routing-styles/rules.json"


class RoutingStyles(unittest.TestCase):
    def route(self,source,folder,rules):
        folder.mkdir()
        target=folder/source.name
        config=folder/"rules.json"
        report=folder/"report.json"
        config.write_text(json.dumps(rules))
        subprocess.run([sys.executable,str(ROOT/"route_board.py"),str(source),str(target),"--rules",str(config),
                        "--report",str(report)],capture_output=True,check=True,timeout=120)
        return pcb.LoadBoard(str(target)),json.loads(report.read_text())

    def test_tangent_arcs_and_taper_on_saved_copper(self):
        rules=json.loads(RULES.read_text())
        policy=rules["nets"]["TX"]
        source=pcb.LoadBoard(str(BOARD))
        source_bytes=BOARD.read_bytes()
        def unchanged(board):
            return sorted((t.m_Uuid.AsString(),rt.geometry_key(t)) for t in board.GetTracks() if t.GetNetname()!="TX")
        with tempfile.TemporaryDirectory() as tmp:
            b,r=self.route(BOARD,Path(tmp)/"a",rules)
            self.assertEqual(r["status"],"routed",r)
            self.assertEqual((r["drc_findings"],r["remaining_opens"]),(0,0))
            self.assertEqual(unchanged(source),unchanged(b))
            tracks=rt.tracks_in(b,"TX")
            arcs=[t for t in tracks if isinstance(t,pcb.PCB_ARC)]
            self.assertEqual(len(arcs),4)
            self.assertTrue(all(abs(pcb.ToMM(a.GetRadius())-1.15)<.001 for a in arcs))
            self.assertEqual(r["events"][0]["widths_mm"],[.18,.24,.3,.36,.42,.48])
            self.assertAlmostEqual(r["length_mm"]["TX"],24.721969,places=5)
            self.assertTrue(rt.width_rule_holds(b,"TX",policy))
            arcs[0].SetWidth(pcb.FromMM(.24))
            self.assertFalse(rt.width_rule_holds(b,"TX",policy))
            self.assertEqual(BOARD.read_bytes(),source_bytes)

    def test_arbitrary_waypoints_and_locked_route(self):
        cfg=json.loads(RULES.read_text())
        p=cfg["nets"]["TX"]
        for key in ("offset_mm","entry_angle_deg","min_length_mm","max_length_mm"):
            p.pop(key)
        p["waypoints_mm"]=[[111.65,84.72],[127.82,84.83]]
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            board,report=self.route(BOARD,root/"a",cfg)
            self.assertEqual(report["status"],"routed",report)
            self.assertGreater(sum(isinstance(t,pcb.PCB_ARC) for t in rt.tracks_in(board,"TX")),1)
            self.assertTrue(rt.planned_geometry_holds(board,"TX",p))
            orig=pcb.LoadBoard(str(BOARD))
            track=rt.tracks_in(orig,"TX")[0]
            track.SetLocked(True)
            locked=root/BOARD.name
            rt.pcb_save(orig,locked)
            rt.stage_context(BOARD,root)
            out,report=self.route(locked,root/"b",cfg)
            self.assertEqual(report["status"],"partial")
            self.assertEqual(report["unmet_geometry_rules"],["TX"])
            self.assertEqual(report["accepted"],0)
            retained=rt.tracks_in(out,"TX")[0]
            self.assertTrue(retained.IsLocked())
            self.assertEqual(rt.geometry_key(retained),rt.geometry_key(track))

    def test_rejects_self_intersection_and_excess_taper_slope(self):
        cfg=json.loads(RULES.read_text())
        p=cfg["nets"]["TX"]
        with self.assertRaisesRegex(ValueError,"intervals"):
            rt.check_rules({**cfg,"nets":{"TX":{**p,"taper_length_mm":.001}}})
        p.pop("offset_mm")
        p.pop("entry_angle_deg")
        p["waypoints_mm"]=[[125.,88.],[112.,88.],[127.,85.]]
        b=pcb.LoadBoard(str(BOARD))
        with self.assertRaisesRegex(ValueError,"crosses"):
            rt.planned_path(rt.by_net(b)["TX"],p,p["width_mm"])
