"""Regression for KiCad SaveBoard failures after rejecting speculative routes."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import pcbnew as pcb
import route_board as rt

ROOT=Path(__file__).resolve().parents[1]


class RouteTransactions(unittest.TestCase):
    def test_connected_three_pad_chains_need_zero_trials_in_both_profiles(self):
        source=ROOT/"examples/manufacturing/assembly.kicad_pcb"
        initial=pcb.LoadBoard(str(source))
        initial.BuildConnectivity()
        for pads in rt.by_net(initial).values():
            self.assertTrue(rt.pads_connected(initial,pads[0],pads[-1]))
        def copper(b):
            return sorted((t.m_Uuid.AsString(),rt.geometry_key(t)) for t in b.GetTracks())
        with tempfile.TemporaryDirectory() as tmp:
            for i,rules in enumerate(({},{"fillet_radius_mm":.4})):
                folder=Path(tmp)/str(i)
                folder.mkdir()
                config=folder/"routing.json"
                config.write_text(json.dumps(rules))
                out=folder/source.name
                report=folder/"routing-result.json"
                frames=folder/"frames"
                subprocess.run([sys.executable,"-X","faulthandler",str(ROOT/"route_board.py"),str(source),str(out),
                                "--rules",str(config),"--report",str(report),"--frames",str(frames)],check=True,
                               stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=90)
                summary=json.loads(report.read_text())
                self.assertEqual((summary["status"],summary["trials"],summary["remaining_opens"]),("routed",0,0))
                self.assertEqual(copper(initial),copper(pcb.LoadBoard(str(out))))
                self.assertEqual(out.read_bytes(),(frames/"000001.kicad_pcb").read_bytes())

    def test_two_rejected_trials_do_not_contaminate_a_passing_third(self):
        source=ROOT/"examples/precompliance/characterization.kicad_pcb"
        cli=Path(sys.executable).with_name("kicad-cli.exe" if sys.platform=="win32" else "kicad-cli")
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            work=folder/source.name
            rt.stage_context(source,folder)
            shutil.copy2(source,work)
            board=pcb.LoadBoard(str(work))
            rt.discard_copper(board,rt.tracks_in(board,"TX"))
            run=rt.RoutingRun(board,work,cli,{},folder/"frames")
            self.assertEqual(run.opens,1)
            self.assertIn("TX",run.open_nets)
            pristine=work.read_bytes()
            code=board.GetNetcodeFromNetname("TX")
            a,b=sorted(rt.xy(p) for p in run.pads["TX"])
            for y in (93.0,94.0):
                new=rt.build_tracks(board,[a,(111.,y),(129.,y),b],pcb.F_Cu,code,.3,.4)
                self.assertFalse(run.test(new))
                self.assertEqual(work.read_bytes(),pristine)
                self.assertEqual(len(rt.tracks_in(run.board,"TX")),0)
            self.assertTrue(run.test(rt.build_tracks(board,[a,b],pcb.F_Cu,code,.3,0)))
            self.assertEqual((run.opens,run.trials,run.accepted),(0,3,1))
            self.assertFalse(run.violations)
            self.assertEqual(work.read_bytes(),(folder/"frames/000002.kicad_pcb").read_bytes())
            self.assertAlmostEqual(rt.length_mm(rt.tracks_in(run.board,"TX")),24.,places=5)
