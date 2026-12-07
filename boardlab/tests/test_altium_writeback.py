"""Exercise actual v6 Board6/Tracks6/Arcs6 data and KiCad's independent importer."""
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import unittest
import uuid

from altium_ole import open_ole
from altium_pcb import _sha,import_pcb,native_records
from altium_writeback import write_pcb


ROOT=Path(__file__).resolve().parents[1]
USB=ROOT/"examples/altium/ch340g/USB_Serial_CH340G.PcbDoc"
ROUTES=re.compile(r'\n\t\((?:segment|arc)\n.*?\n\t\)',re.S)


def edit_usb_centerline(text):
    """Keep pad endpoints, move the midpoint 40 µm and create two native straights."""
    route=next(m for m in ROUTES.finditer(text) if "(start 165.1381 107.59061)" in m[0] and "(end 165.1381 105.35658)" in m[0])
    first=route[0].replace("(end 165.1381 105.35658)","(end 165.1781 106.4736)")
    second=route[0].replace("(start 165.1381 107.59061)","(start 165.1781 106.4736)")
    second=re.sub(r'\(uuid "[^"]+"\)',f'(uuid "{uuid.uuid4()}")',second)
    return text[:route.start()]+first+second+text[route.end():]


def save_proof(target,result):
    if location:=os.environ.get("BOARDLAB_TEST_NATIVE_PROOF"):
        folder=Path(location).resolve()
        folder.mkdir(parents=True,exist_ok=True)
        copy=folder/target.name
        shutil.copy2(target,copy)
        result=dict(result,archived_output=str(copy))
        if (folder/Path(result["source"]).name).exists():
            result["archived_source"]=str(folder/Path(result["source"]).name)
        assert _sha(copy)==result["output_sha256"]
        copy.with_suffix(".json").write_text(json.dumps(result,indent=2))


@unittest.skipUnless(os.name=="nt","Native compound-file editing uses Windows structured storage")
class NativePcbWriteback(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory()
        cls.root=Path(cls.tmp.name)
        cls.base=cls.root/"base"/"usb.kicad_pcb"
        cls.proof=import_pcb(USB,cls.base)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def selected(self):
        directory=self.root/self._testMethodName
        shutil.copytree(self.base.parent,directory)
        return directory/self.base.name

    def test_binary_import_and_rules(self):
        self.assertEqual(self.proof["converted"]["segments"],164)
        self.assertEqual(self.proof["converted"]["vias"],18)
        self.assertEqual(self.proof["converted"]["footprints"],17)
        self.assertTrue(self.proof["serialized_readback_verified"])
        self.assertEqual(self.proof["source"]["sha256"],_sha(USB))
        self.assertTrue(self.proof["project_settings"]["classes"])
        self.assertTrue(self.base.with_suffix(".kicad_pro").is_file())
        with self.assertRaises(ValueError):
            import_pcb(USB,self.base)

    def test_new_path_split(self):
        selected=self.selected()
        selected.write_text(edit_usb_centerline(selected.read_text(encoding="utf-8")),encoding="utf-8")
        target=selected.with_name("two-segment.PcbDoc")
        proof=write_pcb(USB,self.base,selected,target)
        self.assertEqual(proof["roundtrip"]["new_drc_findings"],0)
        self.assertEqual(proof["roundtrip"]["native_reread_opens"],0)
        self.assertTrue(proof["roundtrip"]["stored_pours_preserved"])
        self.assertEqual({e["operation"] for e in proof["edits"]},{"update","append"})
        self.assertTrue(all(e["net"]=="NetLED1_1" for e in proof["edits"]))
        with open_ole(USB) as a,open_ole(target) as b:
            old=[row for _,row in native_records(a.openstream("Tracks6/Data").read(),4)]
            new=[row for _,row in native_records(b.openstream("Tracks6/Data").read(),4)]
            self.assertEqual(len(new),len(old)+1)
            self.assertEqual([i for i,(x,y) in enumerate(zip(old,new)) if x!=y],[387])
            self.assertEqual(sum(x!=y for x,y in zip(old[387][:13],new[387][:13])),0)
            self.assertEqual(old[387][29:],new[387][29:])
        save_proof(target,proof)

    def test_native_circular_arc_path_and_width(self):
        selected=self.selected()
        text=selected.read_text(encoding="utf-8")
        route=next(m for m in ROUTES.finditer(text) if "(start 165.1381 107.59061)" in m[0] and "(end 165.1381 105.35658)" in m[0])
        first=route[0].replace("(end 165.1381 105.35658)","(end 165.1381 106.4736)")
        arc=route[0].replace("(segment","(arc").replace("(start 165.1381 107.59061)","(start 165.1381 106.4736)\n\t\t(mid 165.1781 105.91509)")
        arc=re.sub(r'\(uuid "[^"]+"\)',f'(uuid "{uuid.uuid4()}")',arc)
        selected.write_text(text[:route.start()]+first+arc+text[route.end():],encoding="utf-8")
        target=selected.with_name("curved.PcbDoc")
        proof=write_pcb(USB,self.base,selected,target)
        self.assertEqual({e["section"] for e in proof["edits"]},{"Tracks6","Arcs6"})
        self.assertEqual(proof["roundtrip"]["native_reread_opens"],0)
        source=self.root/"curvebase"/"curved.kicad_pcb"
        imported=import_pcb(target,source)
        self.assertEqual(imported["converted"]["arcs"],1)
        amended=self.root/"curveedit"/source.name
        shutil.copytree(source.parent,amended.parent)
        actual=amended.read_text(encoding="utf-8")
        existing_arc=next(m for m in ROUTES.finditer(actual) if "\n\t(arc" in m[0])
        updated=existing_arc[0].replace("(width 0.4)","(width 0.42)")
        self.assertNotEqual(updated,existing_arc[0])
        amended.write_text(actual[:existing_arc.start()]+updated+actual[existing_arc.end():],encoding="utf-8")
        wider=amended.with_name("curved-wider.PcbDoc")
        second=write_pcb(target,source,amended,wider)
        self.assertEqual(len(second["edits"]),1)
        self.assertEqual(second["edits"][0]["section"],"Arcs6")
        self.assertEqual(second["roundtrip"]["new_drc_findings"],0)
        save_proof(target,proof)
        save_proof(wider,second)
        geometry=self.root/"adjusted"/source.name
        shutil.copytree(source.parent,geometry.parent)
        bend=re.sub(r'\(mid ([0-9.]+) ([0-9.]+)\)',lambda m:f"(mid {float(m[1])+0.012:.6f} {m[2]})",existing_arc[0])
        self.assertNotEqual(bend,existing_arc[0])
        geometry.write_text(actual[:existing_arc.start()]+bend+actual[existing_arc.end():],encoding="utf-8")
        reshaped=geometry.with_name("curved-reshaped.PcbDoc")
        third=write_pcb(target,source,geometry,reshaped)
        self.assertEqual(len(third["edits"]),1)
        self.assertEqual(third["edits"][0]["operation"],"update")
        self.assertEqual(third["edits"][0]["section"],"Arcs6")
        self.assertEqual(third["roundtrip"]["native_reread_raw_opens"],0)
        save_proof(reshaped,third)

    def test_reject_new_open(self):
        selected=self.selected()
        text=selected.read_text(encoding="utf-8")
        old="(end 165.1381 105.35658)"
        self.assertEqual(text.count(old),1)
        moved=text.replace(old,"(end 175.1381 105.35658)").replace("(start 165.1381 107.59061)","(start 175.1381 107.59061)")
        selected.write_text(moved,encoding="utf-8")
        target=selected.with_name("broken.PcbDoc")
        with self.assertRaisesRegex(RuntimeError,"raw open count|worsens DRC or differs from selected connectivity"):
            write_pcb(USB,self.base,selected,target)
        self.assertFalse(target.exists())

    def test_reject_via_edit_and_preserve_original(self):
        selected=self.selected()
        text=selected.read_text(encoding="utf-8")
        changed,n=re.subn(r'(\n\t\(via\n.*?\(size )[^)]+',r'\g<1>1.05',text,1,flags=re.S)
        self.assertEqual(n,1)
        selected.write_text(changed,encoding="utf-8")
        target=selected.with_name("via.PcbDoc")
        with self.assertRaisesRegex(RuntimeError,"outside routed copper"):
            write_pcb(USB,self.base,selected,target)
        self.assertFalse(target.exists())
        self.assertEqual(_sha(USB),self.proof["source"]["sha256"])


if __name__=="__main__":
    unittest.main()
