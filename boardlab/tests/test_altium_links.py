"""Distinguish pin-set aliases, unmatched source parts and genuine cross-net assignments."""
from pathlib import Path
import tempfile
import unittest

from altium_links import _compare_sets, compare_project
from altium_pcb import import_pcb
from altium_schematic import import_schematic


class AltiumProjectLinks(unittest.TestCase):
    def test_split_and_merge(self):
        sch = {"a": {("R1", "1"), ("R2", "1")}, "b": {("R3", "1")}, "c": {("C1", "1")}}
        pcb = {"d": {("R1", "1"), ("R3", "1")}, "e": {("R2", "1")}, "f": {("C1", "1")}}
        out = _compare_sets(sch, pcb)
        self.assertEqual(out["schematic_split_across_pcb_nets"][0]["pcb_nets"], ["d","e"])
        self.assertEqual(out["pcb_merges_schematic_nets"][0]["schematic_nets"], ["a","b"])
        self.assertEqual(out["exact_membership_aliases"], [{"schematic":"c","pcb":"f","pins":[["C1","1"]]}])

    def test_real_ch340g_snapshots(self):
        source = Path(__file__).resolve().parents[1] / "examples/altium/ch340g/USB_Serial_CH340G"
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            sch, pcb = folder / "usb.kicad_sch", folder / "usb.kicad_pcb"
            import_pcb(source.with_suffix(".PcbDoc"), pcb)
            import_schematic(source.with_suffix(".SchDoc"), sch)
            out = compare_project(sch, pcb)
            self.assertEqual(out["only_in_schematic"], ["XT1"])
            self.assertEqual(len(out["footprint_exact_matches"]), 17)
            self.assertEqual(len(out["complete_pin_sets"]["exact_membership_aliases"]), 5)
            self.assertEqual(out["schematic_unconnected_singletons_on_unassigned_pads"][0]["pin"], ["U1","15"])
            self.assertFalse(out["shared_reference_pin_sets"]["partial_overlap"])


if __name__ == "__main__":
    unittest.main()
