"""KiCad Python and the real atlc executable are required for these integration tests."""
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

import pcbnew
from PIL import Image, ImageDraw

import route_board
from impedance_suite import _atlc, _options, _section, _stackup, measure_impedance, tune_impedance


ROOT=Path(__file__).resolve().parents[1]
BOARD=ROOT/"examples/precompliance/characterization.kicad_pcb"
PROFILE=ROOT/"examples/impedance/profile.json"


class ControlledImpedanceTests(unittest.TestCase):
    def test_field_solver_agrees_with_analytic_vacuum_coax(self):
        # Analytical coax characteristic impedance, PEC conductors, b/a=3.
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            im=Image.new("RGB",(192,192),"#00ff00")
            draw=ImageDraw.Draw(im)
            draw.ellipse((24,24,168,168),fill="white")
            draw.ellipse((72,72,120,120),fill="red")
            im.save(folder/"coax.bmp")
            result=subprocess.run([_atlc({}),"-s","-S","-c","0.00004","coax.bmp"],cwd=folder,
                                  capture_output=True,text=True,check=True,timeout=90)
            ohm=float(re.search(r"\bZo=\s*([\d.]+)",result.stdout)[1])
            expected=59.9584916*math.log(3)
            self.assertLess(abs(ohm/expected-1),.03)

    def test_reference_void_and_single_rail_are_rejected(self):
        cfg=json.loads(PROFILE.read_text())
        b=pcbnew.LoadBoard(str(BOARD))
        b.BuildConnectivity()
        stack=_stackup(BOARD,cfg)
        pair=_options(cfg)[1]
        original=_section(b,stack,pair,1.5)
        self.assertAlmostEqual(original["gap_mm"],.84,places=4)
        # Materialize independent input boards. The Windows SWIG bindings mishandle
        # a removed zone followed by a removed track on the same in-memory board.
        text=BOARD.read_text(encoding="utf-8")
        with self.assertRaisesRegex(ValueError,"continuous filled reference"):
            _section(b,{**stack,"ground":"missing-return"},pair,1.5)
        dn=re.search(r'\(net (\d+) "DN"\)',text)[1]
        pattern=r"(?ms)^\t\(segment\s.*?^\t\)\s*$"
        incomplete=re.sub(pattern,lambda m:"" if f"(net {dn})" in m[0] else m[0],text)
        self.assertNotEqual(incomplete,text)
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/BOARD.name
            # A 0.2 mm slot cuts into the saved ground island from its top edge.
            # Ground pads elsewhere remain connected on this same island.
            edge="(xy 100.6245 80.5005) (xy 139.3755 80.5005)"
            self.assertIn(edge,text)
            slot="(xy 116 80.5005) (xy 116 96) (xy 116.2 96) (xy 116.2 80.5005)"
            path.write_text(text.replace(edge,edge.replace(") (",") "+slot+" (")),encoding="utf-8")
            interrupted=pcbnew.LoadBoard(str(path))
            interrupted.BuildConnectivity()
            with self.assertRaisesRegex(ValueError,"continuous filled reference"):
                _section(interrupted,stack,pair,1.5)
            path.write_text(incomplete,encoding="utf-8")
            damaged=pcbnew.LoadBoard(str(path))
            damaged.BuildConnectivity()
            with self.assertRaisesRegex(ValueError,"disconnected"):
                _section(damaged,stack,pair,1.5)

    def test_tune_and_independently_reload_checked_copper(self):
        cfg=json.loads(PROFILE.read_text())
        # A deliberately bounded sweep containing known good and poor dimensions.
        cfg["lines"][0]["widths_mm"]=[.24,.38]
        cfg["lines"][1].update(widths_mm=[.30],gaps_mm=[.16,.28])
        source_hash=hashlib.sha256(BOARD.read_bytes()).digest()
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            path=folder/BOARD.name
            result=tune_impedance(BOARD,path,folder/"tuning",cfg)
            self.assertEqual(result["status"],"pass",result)
            self.assertEqual(hashlib.sha256(BOARD.read_bytes()).digest(),source_hash)
            for ext in (".kicad_dru",".kicad_pro",".kicad_sch"):
                companion=BOARD.with_suffix(ext)
                if companion.is_file():
                    shutil.copy2(companion,path.with_suffix(ext))
            cli=Path(sys.executable).with_name("kicad-cli.exe" if sys.platform=="win32" else "kicad-cli")
            report=folder/"parity.json"
            subprocess.run([str(cli),"pcb","drc","--schematic-parity","--exit-code-violations","--format","json",
                            "-o",str(report),str(path)],check=True,capture_output=True)
            checks=json.loads(report.read_text("utf-8-sig"))
            for key in ("violations","schematic_parity","unconnected_items"):
                self.assertFalse(checks[key],key)
            verified=measure_impedance(path,folder/"readback",cfg)
            self.assertEqual(verified["status"],"pass",verified)
            single,pair=verified["lines"]
            self.assertAlmostEqual(single["width_mm"],.38,places=6)
            self.assertAlmostEqual(pair["gap_mm"],.28,places=6)
            self.assertEqual(pair["refined"]["mode"],"Zdiff")
            self.assertAlmostEqual(*pair["path_lengths_mm"],places=5)
            self.assertGreater(pair["uniform_length_mm"],10)
            self.assertFalse((folder/"rejected.kicad_pcb").exists())
            impossible={**cfg,"lines":[dict(net="TX",target_ohm=250,tolerance_ohm=.2,widths_mm=[.38])]}
            failed=tune_impedance(BOARD,folder/"rejected.kicad_pcb",folder/"failed",impossible)
            self.assertEqual(failed["status"],"fail")
            self.assertFalse((folder/"rejected.kicad_pcb").exists())

    def test_rotated_complete_board_tunes_in_place_at_37_and_90_degrees(self):
        cfg=json.loads(PROFILE.read_text())
        cfg["lines"][0]["widths_mm"]=[.38]
        cfg["lines"][1].update(widths_mm=[.30],gaps_mm=[.28])
        def unchanged(b):
            tracks=sorted((t.m_Uuid.AsString(), tuple(t.GetStart()), tuple(t.GetEnd()),t.GetWidth(),t.GetLayer())
                          for t in b.GetTracks() if t.GetNetname() not in {"DP","DN","TX"})
            parts=sorted((fp.m_Uuid.AsString(),tuple(fp.GetPosition()),fp.GetOrientationDegrees()) for fp in b.GetFootprints())
            return tracks,parts
        for degree in (37,90):
            with self.subTest(degree=degree), tempfile.TemporaryDirectory() as temp:
                directory=Path(temp)
                route_board.stage_context(BOARD,directory)
                source=directory/BOARD.name
                out=directory/"tuned"/BOARD.name
                # KiCad converts stock rectangular footprint graphics to polygons
                # on a non-cardinal rotation, triggering a library mismatch. Use
                # an actual coupon library built with four separate courtyard edges.
                library=ROOT/"examples/impedance/ProbeFixture.pretty"
                (directory/"fp-lib-table").write_text(
                    f'(fp_lib_table (version 7) (lib (name "ProbeFixture")(type "KiCad")(uri "{library.as_posix()}")(options "")(descr "")))')
                courtyard="\n".join(line for line in (library/"Dual_1.02mm.kicad_mod").read_text().splitlines()
                                    if "(fp_line " in line)
                def fixture_footprint(m):
                    fp=m[0].replace("Resistor_SMD:R_0402_1005Metric","ProbeFixture:Dual_1.02mm")
                    fp=re.sub(r"(?ms)^\t\t\(fp_\w+\s.*?^\t\t\)\n","",fp)
                    return fp.replace('\t\t(pad "1"',courtyard+'\n\t\t(pad "1"')
                pattern=r'(?ms)^\t\(footprint "Resistor_SMD:R_0402_1005Metric"\s.*?^\t\)'
                source.write_text(re.sub(pattern,fixture_footprint,BOARD.read_text()),encoding="utf-8")
                board=pcbnew.LoadBoard(str(source))
                center=board.GetBoardEdgesBoundingBox().GetCenter()
                angle=pcbnew.EDA_ANGLE(degree,pcbnew.DEGREES_T)
                for item in [*board.GetDrawings(),*board.GetFootprints(),*board.GetTracks(),*board.Zones()]:
                    item.Rotate(center,angle)
                route_board.refill(board)
                route_board.pcb_save(board,source)
                before=unchanged(pcbnew.LoadBoard(str(source)))
                original=source.read_bytes()
                called=[]
                def report(stage,detail):
                    self.assertEqual(threading.current_thread(),threading.main_thread())
                    called.append((stage,detail))
                result=tune_impedance(source,out,directory/"analysis",cfg,on_progress=report)
                self.assertEqual(result["status"],"pass",result)
                self.assertTrue(any("TX" in d for s,d in called if s=="Solving impedance candidates"))
                self.assertTrue(any("DP/DN" in d for s,d in called if s=="Measured impedance"))
                self.assertEqual(source.read_bytes(),original)
                self.assertEqual(unchanged(pcbnew.LoadBoard(str(out))),before)
                single,pair=result["lines"]
                self.assertAlmostEqual(abs(single["axis_unit_xy"][1]),math.sin(math.radians(degree)),places=6)
                self.assertAlmostEqual(pair["gap_mm"],.28,places=6)
                self.assertAlmostEqual(*pair["path_lengths_mm"],places=5)
                self.assertAlmostEqual(pair["uniform_length_mm"],19.8,places=5)
                self.assertEqual(result["attempts"][-1]["drc_findings"],0)
                self.assertEqual(result["attempts"][-1]["opens"],0)


if __name__=="__main__":
    unittest.main()
