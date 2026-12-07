"""Native Windows compound storage against actual, separately licensed Altium files."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest

from altium_cfb import rewrite_streams
from altium_ole import open_ole

FIXTURE = Path(__file__).resolve().parents[1]/"examples/altium/ch340g"
BOARD = FIXTURE/"USB_Serial_CH340G.PcbDoc"
SCHEMATIC = FIXTURE/"USB_Serial_CH340G.SchDoc"


@unittest.skipUnless(os.name=="nt","variable-size structured storage uses the Windows implementation")
class AltiumCompoundFile(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_cross_mini_fat_and_difat_verify_every_payload(self):
        target = self.root/"large.PcbDoc"
        # Over 109 FAT sectors force additional DIFAT sectors on the original 512-byte-sector document.
        values = {("Arcs6","Header"):b"X"*10_500_000,("Board6","Data"):b"",
                  ("Classes6","Data"):b"M"*4095,("Arcs6","Data"):b"F"*4096}
        result = rewrite_streams(BOARD,target,values)
        self.assertEqual(len(result["changed_streams"]),len(values))
        self.assertEqual(result["unchanged_stream_count"],111)
        with open_ole(BOARD) as src,open_ole(target) as dst:
            self.assertEqual(src.listdir(streams=True,storages=True),dst.listdir(streams=True,storages=True))
            for p in src.listdir():
                expected = values.get(tuple(p))
                if expected is None:
                    expected = src.openstream(p).read()
                self.assertEqual(dst.openstream(p).read(),expected,p)
            self.assertGreater(dst.num_difat_sectors,0)
        raw_hash = hashlib.sha256(BOARD.read_bytes()).hexdigest()
        source = json.loads((FIXTURE/"BOARDLAB-PROVENANCE.json").read_text())["files"]
        self.assertEqual(raw_hash,next(s["sha256"] for s in source if s["file"]==BOARD.name))

    def test_flat_schematic_and_exact_noop(self):
        with open_ole(SCHEMATIC) as src:
            file_header = src.openstream("FileHeader").read()
        unchanged = self.root/"same.SchDoc"
        result = rewrite_streams(SCHEMATIC,unchanged,{"FileHeader":file_header})
        self.assertEqual(result["changed_streams"],[])
        self.assertEqual(unchanged.read_bytes(),SCHEMATIC.read_bytes())
        result = rewrite_streams(SCHEMATIC,self.root/"grown.SchDoc",{"FileHeader":file_header+b"extra"})
        self.assertEqual(result["unchanged_stream_count"],2)

    def test_missing_stream_conflicting_alias_and_destination(self):
        target = self.root/"candidate.PcbDoc"
        with self.assertRaises(KeyError):
            rewrite_streams(BOARD,target,{"NoSuchGroup/Data":b"x"})
        self.assertFalse(target.exists())
        self.assertEqual(list(self.root.iterdir()),[])
        with self.assertRaises(ValueError):
            rewrite_streams(BOARD,target,{"Arcs6/Data":b"x",("Arcs6","Data"):b"y"})
        target.write_bytes(b"existing")
        with self.assertRaises(FileExistsError):
            rewrite_streams(BOARD,target,{})
        self.assertEqual(target.read_bytes(),b"existing")
