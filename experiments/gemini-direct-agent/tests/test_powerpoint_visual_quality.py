import json, os, subprocess, tempfile, unittest, zipfile
from pathlib import Path
import xml.etree.ElementTree as ET
import sys
APP=Path(__file__).resolve().parents[1]; sys.path.insert(0,str(APP))
import openrouter_student_keys as osk
A="http://schemas.openxmlformats.org/drawingml/2006/main"; P="http://schemas.openxmlformats.org/presentationml/2006/main"
NS={"a":A,"p":P}
def normalize(path,lang):
    tmp=path.with_suffix(".normalized.pptx")
    with zipfile.ZipFile(path) as zin, zipfile.ZipFile(tmp,"w",zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data=zin.read(item.filename)
            if item.filename.startswith("ppt/slides/slide") and item.filename.endswith(".xml"):
                root=ET.fromstring(data)
                for shape in root.findall(".//p:sp",NS):
                    text="".join(n.text or "" for n in shape.findall(".//a:t",NS)); brand="NABIL AI" in text
                    rtl="0" if brand or lang=="en" else "1"; align="l" if brand or lang=="en" else "r"
                    for para in shape.findall(".//a:p",NS):
                        ppr=para.find("a:pPr",NS)
                        if ppr is None: ppr=ET.SubElement(para,f"{{{A}}}pPr")
                        ppr.set("rtl",rtl); ppr.set("algn",align)
                data=ET.tostring(root,encoding="utf-8",xml_declaration=True)
            zout.writestr(item,data)
    tmp.replace(path)
def mutate(path,slide_no,fn):
    bad=path.with_name(path.stem+"-invalid.pptx")
    with zipfile.ZipFile(path) as zin, zipfile.ZipFile(bad,"w",zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data=zin.read(item.filename)
            if item.filename==f"ppt/slides/slide{slide_no}.xml":
                root=ET.fromstring(data); fn(root); data=ET.tostring(root,encoding="utf-8",xml_declaration=True)
            zout.writestr(item,data)
    return bad
class PowerPointVisualQualityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory(prefix="nabil-pptx-visual-")
        cls.fixtures=Path(os.environ.get("PPTX_FIXTURE_DIR",Path(cls.tmp.name)/"fixtures"))
        cls.previews=Path(os.environ.get("PPTX_PREVIEW_DIR",Path(cls.tmp.name)/"previews"))
        cls.fixtures.mkdir(parents=True,exist_ok=True); cls.previews.mkdir(parents=True,exist_ok=True)
        module=os.environ.get("PPTXGENJS_MODULE","pptxgenjs"); env=os.environ.copy()
        if os.path.isabs(module): env["NODE_PATH"]=str(Path(module).resolve().parent)
        subprocess.run(["node",str(APP/"tests"/"powerpoint_visual_fixtures.mjs"),str(cls.fixtures)],check=True,env=env,capture_output=True,text=True)
        for lang in ("ar","en"): normalize(cls.fixtures/f"nabil-{lang}.pptx",lang)
        cls.reports={lang:osk._pptx_validate_artifact((cls.fixtures/f"nabil-{lang}.pptx").read_bytes()) for lang in ("ar","en")}
        cls.rendered=[]
        for lang in ("ar","en"):
            pptx=cls.fixtures/f"nabil-{lang}.pptx"; profile=Path(cls.tmp.name)/f"lo-{lang}"
            subprocess.run(["libreoffice","--headless",f"-env:UserInstallation=file://{profile}","--convert-to","pdf","--outdir",str(cls.previews),str(pptx)],check=True,capture_output=True,text=True,timeout=120)
            pdf=cls.previews/f"nabil-{lang}.pdf"
            subprocess.run(["pdftoppm","-png","-r","110","-f","1","-l","3",str(pdf),str(cls.previews/lang)],check=True,capture_output=True,text=True,timeout=120)
            for page,role in ((1,"cover"),(2,"content"),(3,"comparison")):
                png=cls.previews/f"{lang}-{page}.png"
                if not png.is_file() or png.stat().st_size<5000: raise AssertionError(f"Missing rendered preview: {png}")
                head=png.read_bytes()[:24]
                if head[:8]!=b"\x89PNG\r\n\x1a\n": raise AssertionError(f"Invalid PNG: {png}")
                width=int.from_bytes(head[16:20],"big"); height=int.from_bytes(head[20:24],"big")
                if width<1000 or height<500: raise AssertionError(f"Preview too small: {png} {width}x{height}")
                cls.rendered.append({"language":lang,"slide":page,"role":role,"file":png.name,"width":width,"height":height})
        (cls.previews/"visual-qa-report.json").write_text(json.dumps({"validation":cls.reports,"rendered":cls.rendered},ensure_ascii=False,indent=2),encoding="utf-8")
        cls.addClassCleanup(cls.tmp.cleanup)
    def test_arabic_fixture_passes_header_geometry_and_rtl(self):
        self.assertTrue(self.reports["ar"]["valid"]); self.assertEqual(self.reports["ar"]["slides"],8)
        self.assertEqual(self.reports["ar"]["layout"]["slides_checked"],8)
        self.assertEqual({x["direction"] for x in self.reports["ar"]["layout"]["layout"]},{"RTL"})
    def test_english_fixture_passes_header_geometry_and_ltr(self):
        self.assertTrue(self.reports["en"]["valid"]); self.assertEqual(self.reports["en"]["slides"],8)
        self.assertEqual(self.reports["en"]["layout"]["slides_checked"],8)
        self.assertEqual({x["direction"] for x in self.reports["en"]["layout"]["layout"]},{"LTR"})
    def test_validator_rejects_wrong_arabic_direction(self):
        source=self.fixtures/"nabil-ar.pptx"
        def wrong(root):
            for shape in root.findall(".//p:sp",NS):
                if "رحلة الماء" in "".join(n.text or "" for n in shape.findall(".//a:t",NS)):
                    ppr=shape.find(".//a:pPr",NS); ppr.set("rtl","0"); ppr.set("algn","l"); return
            raise AssertionError("Arabic title not found")
        with self.assertRaisesRegex(RuntimeError,"RTL"): osk._pptx_validate_artifact(mutate(source,1,wrong).read_bytes())
    def test_validator_rejects_header_overlap(self):
        source=self.fixtures/"nabil-en.pptx"
        def overlap(root):
            tree=root.find(".//p:spTree",NS); shape=ET.SubElement(tree,f"{{{P}}}sp")
            nv=ET.SubElement(shape,f"{{{P}}}nvSpPr"); ET.SubElement(nv,f"{{{P}}}cNvPr",{"id":"999","name":"overlap"})
            ET.SubElement(nv,f"{{{P}}}cNvSpPr"); ET.SubElement(nv,f"{{{P}}}nvPr")
            sppr=ET.SubElement(shape,f"{{{P}}}spPr"); xf=ET.SubElement(sppr,f"{{{A}}}xfrm")
            ET.SubElement(xf,f"{{{A}}}off",{"x":str(int(.6*914400)),"y":str(int(.25*914400))})
            ET.SubElement(xf,f"{{{A}}}ext",{"cx":str(int(.5*914400)),"cy":str(int(.25*914400))})
            tx=ET.SubElement(shape,f"{{{P}}}txBody"); ET.SubElement(tx,f"{{{A}}}bodyPr"); ET.SubElement(tx,f"{{{A}}}lstStyle")
            para=ET.SubElement(tx,f"{{{A}}}p"); ET.SubElement(para,f"{{{A}}}pPr",{"rtl":"0","algn":"l"})
            run=ET.SubElement(para,f"{{{A}}}r"); ET.SubElement(run,f"{{{A}}}rPr"); ET.SubElement(run,f"{{{A}}}t").text="overlap"
        with self.assertRaisesRegex(RuntimeError,"تتداخل"): osk._pptx_validate_artifact(mutate(source,1,overlap).read_bytes())
    def test_six_libreoffice_previews_cover_content_comparison_in_both_languages(self):
        self.assertEqual(len(self.rendered),6)
        self.assertEqual({x["role"] for x in self.rendered},{"cover","content","comparison"})
        self.assertEqual({x["language"] for x in self.rendered},{"ar","en"})
if __name__=="__main__": unittest.main()
