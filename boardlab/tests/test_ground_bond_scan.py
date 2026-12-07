"""Native copper connectivity, assembly state, and independent bond-cycle regressions."""
from pathlib import Path
import sys
import tempfile
import unittest

from ground_bond_scan import continuous_tie_group,scan_board_bonds

try:
    import pcbnew as k
except ImportError:
    k=None

ROOT=Path(__file__).resolve().parents[1]
SOURCE=ROOT/"examples/split-ground/split-ground.kicad_pcb"


@unittest.skipUnless(k,"KiCad's Python binding required")
class GroundBondScannerTests(unittest.TestCase):
    def test_native_parallel_resistor_dnp_open_and_tie(self):
        path=Path(sys.executable).resolve().parents[1]/"share/kicad/footprints"
        if not path.is_dir():
            self.skipTest("KiCad standard footprint libraries required")
        native=scan_board_bonds(SOURCE,["AGND","DGND"])
        self.assertEqual(native["cycle_rank"],0)
        self.assertEqual(native["bonds"][0]["pads"],["R1.1","R1.2"])
        with tempfile.TemporaryDirectory() as temp:
            target=Path(temp)/"bonds.kicad_pcb"
            for kind,options,rank,count in [
                ("resistor",{},1,2),
                ("resistor",{"dnp":True},0,1),
                ("resistor",{"open":True},0,1),
                ("resistor",{"island":True},0,2),
                ("resistor",{"resistance":"1R"},0,1),
                ("tie",{},1,2),
                ("tie",{"dnp":True},1,2),
                ("tie",{"no_bridge":True},0,1)]:
                with self.subTest(kind=kind,options=options):
                    board=k.LoadBoard(str(SOURCE))
                    r=next(f for f in board.GetFootprints() if f.GetReference()=="R1")
                    lib,name=(("Resistor_SMD","R_0805_2012Metric") if kind=="resistor" else ("NetTie","NetTie-2_SMD_Pad0.5mm"))
                    bridge=k.FootprintLoad(str(path/(lib+".pretty")),name)
                    bridge.SetReference("R2" if kind=="resistor" else "NT1")
                    bridge.SetDNP(bool(options.get("dnp")))
                    bridge.SetValue(options.get("resistance","0R") if kind=="resistor" else "NetTie")
                    bridge.SetPosition(r.GetPosition()+k.VECTOR2I(0,k.FromMM(5)))
                    if options.get("no_bridge"):
                        for item in list(bridge.GraphicalItems()):
                            if item.GetLayer()==k.F_Cu:
                                bridge.Remove(item)
                    board.Add(bridge)
                    for p in bridge.Pads():
                        original=next(q for q in r.Pads() if q.GetNumber()==p.GetNumber())
                        p.SetNetCode(original.GetNetCode())
                        if p.GetNumber()=="2" and options.get("open"):
                            continue
                        track=k.PCB_TRACK(board)
                        track.SetLayer(k.F_Cu)
                        track.SetNetCode(p.GetNetCode())
                        track.SetWidth(k.FromMM(.2))
                        track.SetStart(p.GetPosition())
                        endpoint=original.GetPosition()
                        if p.GetNumber()=="2" and options.get("island"):
                            endpoint=p.GetPosition()+k.VECTOR2I(0,k.FromMM(1))
                        track.SetEnd(endpoint)
                        board.Add(track)
                    k.SaveBoard(str(target),board)
                    if kind=="tie":
                        self.assertEqual(continuous_tie_group(board,bridge,"1","2"),not options.get("no_bridge",False))
                    result=scan_board_bonds(target,["AGND","DGND"])
                    self.assertEqual(result["cycle_rank"],rank,result)
                    self.assertEqual(len(result["bonds"]),count,result)
                    if rank:
                        self.assertEqual(set(result["cycles"][0]["bonds"]),{b["id"] for b in result["bonds"]})
                    if kind=="tie" and options.get("dnp"):
                        self.assertTrue(next(b for b in result["bonds"] if b["ref"]=="NT1")["footprint_dnp"])

    def test_three_way_tie_is_a_single_junction(self):
        library=Path(sys.executable).resolve().parents[1]/"share/kicad/footprints/NetTie.pretty"
        if not library.is_dir():
            self.skipTest("KiCad standard net-tie library required")
        nets=["AGND","DGND","CHASSIS"]
        board=k.BOARD()
        for net in nets:
            board.Add(k.NETINFO_ITEM(board,net))
        with tempfile.TemporaryDirectory() as temp:
            target=Path(temp)/"junction.kicad_pcb"
            first={}
            for index in range(2):
                fp=k.FootprintLoad(str(library),"NetTie-3_SMD_Pad0.5mm")
                fp.SetReference(f"NT{index+1}")
                fp.SetPosition(k.VECTOR2I(k.FromMM(100),k.FromMM(80+index*8)))
                board.Add(fp)
                for pad in fp.Pads():
                    number=pad.GetNumber()
                    pad.SetNet(board.FindNet(nets[int(number)-1]))
                    track=k.PCB_TRACK(board)
                    track.SetLayer(k.F_Cu)
                    track.SetNetCode(pad.GetNetCode())
                    track.SetWidth(k.FromMM(.15))
                    track.SetStart(pad.GetPosition())
                    track.SetEnd(first.get(number,pad.GetPosition()+k.VECTOR2I(0,k.FromMM(3))))
                    first[number]=pad.GetPosition()
                    board.Add(track)
                k.SaveBoard(str(target),board)
                result=scan_board_bonds(target,nets)
                self.assertEqual(len(result["bonds"]),index+1,result)
                self.assertEqual(len(result["bonds"][0]["terminals"]),3)
                self.assertEqual(result["cycle_rank"],index*2,result)
