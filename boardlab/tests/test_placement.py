import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import pcbnew as pcb
import placement_suite as place
import route_board as rt

ROOT=Path(__file__).resolve().parents[1]
BOARD=ROOT/"examples/precompliance/characterization.kicad_pcb"
CFG=json.loads((ROOT/"examples/placement/options.json").read_text())


class PlacementTests(unittest.TestCase):
    def stage(self,folder):
        p=folder/BOARD.name
        shutil.copy2(BOARD,p)
        rt.stage_context(BOARD,folder)
        shutil.copy2(BOARD.with_suffix(".kicad_sch"),p.with_suffix(".kicad_sch"))
        return p

    def test_moved_signal_is_rerouted_closed_and_other_tracks_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            private=self.stage(folder)
            opts=place.placement_options(private,CFG)
            self.assertEqual(opts["status"],"pass",opts)
            self.assertEqual(len(opts["moves"]),6)
            moved=next(m for m in opts["moves"] if m["ref"]=="TP1" and m["rotation_deg"]==90)
            result=place.apply_placement(private,CFG,moved)
            self.assertEqual(result["status"],"pass",result)
            self.assertEqual(result["affected_nets"],["TX"])
            self.assertEqual(result["remaining_opens"],1)
            out=folder/"routed"
            out.mkdir()
            routed=self.stage(out)
            cfg=out/"rules.json"
            cfg.write_text(json.dumps(dict(only_nets=result["affected_nets"],layers=["F.Cu"])))
            subprocess.run([sys.executable,str(ROOT/"route_board.py"),str(private),str(routed),"--rules",str(cfg)],check=True,capture_output=True)
            check=place.check_placement(BOARD,routed,CFG)
            self.assertEqual(check["status"],"pass",check)
            self.assertEqual(check["moves"],[moved])
            cli=Path(sys.executable).with_name("kicad-cli.exe" if sys.platform=="win32" else "kicad-cli")
            drc=out/"native.json"
            subprocess.run([str(cli),"pcb","drc","--format","json","--schematic-parity","--exit-code-violations",
                            "-o",str(drc),str(routed)],capture_output=True,check=True)
            r=json.loads(drc.read_text("utf-8-sig"))
            self.assertFalse(r["violations"] or r["unconnected_items"] or r["schematic_parity"],r)
            def unchanged(path):
                b=pcb.LoadBoard(str(path))
                return sorted((t.m_Uuid.AsString(),rt.geometry_key(t)) for t in b.GetTracks() if t.GetNetname()!="TX")
            self.assertEqual(unchanged(BOARD),unchanged(routed))

    def test_plane_connected_pad_and_rollback_of_overlap(self):
        with tempfile.TemporaryDirectory() as tmp:
            board=self.stage(Path(tmp))
            opts=place.placement_options(board,CFG)
            moved=next(m for m in opts["moves"] if m["ref"]=="TP5")
            r=place.apply_placement(board,CFG,moved)
            self.assertEqual(r["status"],"pass",r)
            self.assertEqual(r["affected_nets"],[])
            self.assertEqual(r["remaining_opens"],0)
            before=board.read_bytes()
            cfg={"movable":{"TP1":{"positions_mm":[[132,86]]}}}
            illegal=place.placement_options(board,cfg)["moves"][0]
            result=place.apply_placement(board,cfg,illegal)
            self.assertEqual(result["status"],"fail")
            self.assertIn("courtyards_overlap",result["detail"])
            self.assertEqual(board.read_bytes(),before)

    def test_native_lock_attached_copper_and_added_footprint_permissions(self):
        with tempfile.TemporaryDirectory() as tmp:
            board=self.stage(Path(tmp))
            b=pcb.LoadBoard(str(board))
            orig=place._parts(b)
            orig["TP1"].SetLocked(True)
            rt.pcb_save(b,board)
            self.assertEqual(place.placement_options(board,CFG)["status"],"error")
            orig["TP1"].SetLocked(False)
            rt.tracks_in(b,"TX")[0].SetLocked(True)
            rt.pcb_save(b,board)
            options=place.placement_options(board,CFG)
            move=next(m for m in options["moves"] if m["ref"]=="TP1")
            result=place.apply_placement(board,CFG,move)
            self.assertEqual(result["status"],"fail")
            self.assertIn("locked copper",result["detail"])
            fp=pcb.FOOTPRINT(b)
            fp.SetReference("TP98")
            fp.SetAttributes(pcb.FP_BOARD_ONLY)
            b.Add(fp)
            changed=Path(tmp)/"added.kicad_pcb"
            rt.pcb_save(b,changed)
            self.assertEqual(place.check_placement(board,changed,CFG)["status"],"fail")
            self.assertEqual(place.check_placement(board,changed,CFG,allowed_additions=["TP98"])["status"],"pass")
            fp.SetAttributes(0)
            rt.pcb_save(b,changed)
            self.assertEqual(place.check_placement(board,changed,CFG,allowed_additions=["TP98"])["status"],"fail")
