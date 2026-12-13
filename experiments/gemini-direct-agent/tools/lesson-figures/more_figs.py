import json
from rdkit import Chem
from rdkit.Chem import AllChem, rdMolDescriptors
from rdkit.Chem.Draw import rdMolDraw2D
import make_figs as M
def multi(smi, groups, w=420, h=230):
    m=Chem.MolFromSmiles(smi)
    for a in m.GetAtoms():
        if a.GetSymbol()=='C':
            n=a.GetTotalNumHs(); a.SetProp('atomLabel','C'+('H' if n else '')+(f'<sub>{n}</sub>' if n>1 else ''))
    AllChem.Compute2DCoords(m)
    ac={}; 
    for g in groups:
        p=Chem.MolFromSmarts(M.MARK[g]); mk=[a.GetIdx() for a in p.GetAtoms() if a.GetAtomMapNum()==1]
        for t in m.GetSubstructMatches(p):
            for i in mk: ac.setdefault(t[i], M.COL[g])
    bc={b.GetIdx():ac[b.GetBeginAtomIdx()] for b in m.GetBonds() if b.GetBeginAtomIdx() in ac and b.GetEndAtomIdx() in ac and ac[b.GetBeginAtomIdx()]==ac[b.GetEndAtomIdx()]}
    d=rdMolDraw2D.MolDraw2DSVG(w,h); o=d.drawOptions(); o.clearBackground=False; o.bondLineWidth=2.6; o.minFontSize=22; o.maxFontSize=30; o.padding=0.14; o.highlightRadius=0.45; o.fixedBondLength=55
    d.DrawMolecule(m, highlightAtoms=list(ac), highlightAtomColors=ac, highlightBonds=list(bc), highlightBondColors=bc); d.FinishDrawing()
    s=d.GetDrawingText(); return s[s.index('<svg'):], rdMolDescriptors.CalcMolFormula(m), M.groups_in(m)
out={}
for k,smi,g,f in [('lactic','CC(O)C(=O)O',['alcohol','acid'],'C3H6O3'),('glycine','NCC(=O)O',['amine','acid'],'C2H5NO2'),
                  ('propanal','CCC=O',['aldehyde'],'C3H6O'),('butanone','CCC(C)=O',['ketone'],'C4H8O')]:
    s,ff,gg=multi(smi,g if k!='propanal' else ['ketone']) if False else multi(smi,g)
    assert ff==f and gg==set(g), (k,ff,gg)
    out[k]={'svg':s,'formula':ff}
json.dump(out,open('figs2.json','w'))
print('extra figures OK:', list(out))
