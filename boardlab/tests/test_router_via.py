"""Exercise custom via padstack identity without ever dispatching scalar via width."""
import unittest
from unittest.mock import patch
from pathlib import Path

import pcbnew as pcb
import dfm_suite
import route_board as rt
import sim_suite


class ViaGeometryTests(unittest.TestCase):
    def test_multilayer_diameters_and_length_dispatch(self):
        board=pcb.BOARD()
        board.SetCopperLayerCount(4)
        via=pcb.PCB_VIA(board)
        via.SetViaType(pcb.VIATYPE_THROUGH)
        via.SetLayerPair(pcb.F_Cu,pcb.B_Cu)
        via.SetPosition(rt.vec((101.,86.)))
        via.SetDrill(pcb.FromMM(.3))
        board.Add(via)
        via.Padstack().SetMode(pcb.PADSTACK.MODE_CUSTOM)
        diameters={pcb.F_Cu:.64,pcb.In1_Cu:.68,pcb.In2_Cu:.72,pcb.B_Cu:.76}
        for layer,width in diameters.items():
            via.SetWidth(layer,pcb.FromMM(width))
        real_width=pcb.PCB_VIA.GetWidth
        # A missing layer fails in Python before a KiCad assertion can be raised.
        def checked_width(item,layer):
            return real_width(item,layer)
        with patch.object(pcb.PCB_VIA,"GetWidth",checked_width),patch.object(pcb.PCB_VIA,"GetLength",side_effect=AssertionError("via length")):
            key=rt.geometry_key(via)
            self.assertEqual(dict(key[3]),{layer:pcb.FromMM(width) for layer,width in diameters.items()})
            self.assertEqual(rt.length_mm([via]),0.)
            base=pcb.Cast_to_PCB_TRACK(via)
            self.assertEqual(rt.geometry_key(base),key)
            self.assertEqual(rt.length_mm([base]),0.)
            via.SetWidth(pcb.In2_Cu,pcb.FromMM(.8))
            self.assertNotEqual(key,rt.geometry_key(via))

    def test_base_track_wrapper_in_dfm_and_dc(self):
        path=Path(__file__).resolve().parents[1]/"examples/precompliance/characterization.kicad_pcb"
        board=pcb.LoadBoard(str(path))
        fp=next(f for f in board.GetFootprints() if f.GetReference()=="R1")
        pad,other=list(fp.Pads())
        via=pcb.PCB_VIA(board)
        via.SetPosition(pad.GetPosition())
        via.SetNetCode(pad.GetNetCode())
        via.SetLayerPair(pcb.F_Cu,pcb.B_Cu)
        via.SetWidth(pcb.F_Cu,pcb.FromMM(.6))
        via.SetDrill(pcb.FromMM(.3))
        board.Add(via)
        base=pcb.Cast_to_PCB_TRACK(via)
        with patch.object(pcb.BOARD,"GetTracks",return_value=[base]),patch.object(pcb.PCB_TRACK,"GetWidth",side_effect=AssertionError("scalar via width")):
            result=dfm_suite._window(board,pad,other,pcb.F_Cu,1.,.05)
            self.assertEqual(result["nearby_vias"],1)
            with self.assertRaisesRegex(ValueError,"no routed trace segments"):
                sim_suite._trace_dc(board,pcb,{"net":pad.GetNetname()},[base],set(),35)
