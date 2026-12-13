"""Draw each example molecule with RDKit, highlight its functional group found by a SMARTS pattern,
and check name / molecular formula / that the group really is (and only is) the one taught."""
import json
from rdkit import Chem
from rdkit.Chem import AllChem, rdMolDescriptors, Draw
from rdkit.Chem.Draw import rdMolDraw2D

GROUPS = {  # SMARTS for each functional group (standard definitions)
 'alcohol':  '[CX4][OX2H]',
 'ether':    '[#6;!$(C=O)][OX2][#6;!$(C=O)]',
 'aldehyde': '[CX3H1](=O)[#6,#1]',
 'ketone':   '[#6][CX3](=O)[#6]',
 'acid':     '[CX3](=O)[OX2H1]',
 'ester':    '[#6][CX3](=O)[OX2][#6]',
 'amine':    '[NX3;H2,H1,H0;!$(NC=O)]',
 'amide':    '[CX3](=O)[NX3]',
}
ALDEHYDE_ANY = '[CX3H1](=O)'
EX = [  # key, name, smiles, expected formula, group, condensed formula shown
 ('alcohol','ethanol','CCO','C2H6O','alcohol','CH₃–CH₂–OH'),
 ('ether','methoxymethane (dimethyl ether)','COC','C2H6O','ether','CH₃–O–CH₃'),
 ('aldehyde','ethanal (acetaldehyde)','CC=O','C2H4O','aldehyde','CH₃–CHO'),
 ('ketone','propanone (acetone)','CC(C)=O','C3H6O','ketone','CH₃–CO–CH₃'),
 ('acid','ethanoic acid (acetic acid)','CC(=O)O','C2H4O2','acid','CH₃–COOH'),
 ('ester','ethyl ethanoate (ethyl acetate)','CC(=O)OCC','C4H8O2','ester','CH₃–COO–CH₂–CH₃'),
 ('amine','methanamine (methylamine)','CN','CH5N','amine','CH₃–NH₂'),
 ('amide','ethanamide (acetamide)','CC(N)=O','C2H5NO','amide','CH₃–CONH₂'),
]
COL = {'alcohol':(0.98,0.55,0.55),'ether':(0.99,0.72,0.42),'aldehyde':(0.45,0.85,0.75),'ketone':(0.45,0.85,0.75),
       'acid':(0.55,0.75,0.98),'ester':(0.55,0.75,0.98),'amine':(0.80,0.62,0.95),'amide':(0.55,0.75,0.98)}

def groups_in(m):
    found=set()
    for g,s in GROUPS.items():
        if m.HasSubstructMatch(Chem.MolFromSmarts(s)): found.add(g)
    # an acid/ester/amide C=O is not a ketone/aldehyde; the O–H of an acid is not an alcohol; ester O is not an ether
    if 'acid' in found or 'ester' in found or 'amide' in found:
        found.discard('ketone')
    return found

MARK = {
 'alcohol':'[CX4][OX2H:1]', 'ether':'[#6;!$(C=O)][OX2:1][#6;!$(C=O)]',
 'aldehyde':'[#6][CX3:1](=[O:1])[#1:1]', 'ketone':'[#6][CX3:1](=[O:1])[#6]',
 'acid':'[CX3:1](=[O:1])[OX2H1:1]', 'ester':'[#6][CX3:1](=[O:1])[OX2:1][#6]',
 'amine':'[NX3;!$(NC=O):1]', 'amide':'[CX3:1](=[O:1])[NX3:1]'}

def svg(m, group, w=420, h=210):
    m = Chem.Mol(m)
    if group == 'aldehyde':   # draw the aldehyde H as its own atom: it is part of the group
        m = Chem.AddHs(m, onlyOnAtoms=tuple(a.GetIdx() for a in m.GetAtoms() if a.GetSymbol()=='C' and a.GetTotalNumHs()==1 and any(b.GetBondTypeAsDouble()==2 for b in a.GetBonds())))
    for a in m.GetAtoms():   # condensed carbons, like the book: CH3, CH2
        if a.GetSymbol()=='C':
            n=a.GetTotalNumHs()
            a.SetProp('atomLabel', 'C' + ('H' if n else '') + (f'<sub>{n}</sub>' if n>1 else ''))
    AllChem.Compute2DCoords(m)
    patt = Chem.MolFromSmarts(MARK[group])
    marked = [a.GetIdx() for a in patt.GetAtoms() if a.GetAtomMapNum()==1]
    atoms = set()
    for t in m.GetSubstructMatches(patt):
        atoms |= {t[i] for i in marked}
    bonds=[b.GetIdx() for b in m.GetBonds() if b.GetBeginAtomIdx() in atoms and b.GetEndAtomIdx() in atoms]
    d=rdMolDraw2D.MolDraw2DSVG(w,h)
    o=d.drawOptions(); o.clearBackground=False; o.bondLineWidth=2.6; o.minFontSize=22; o.maxFontSize=30; o.padding=0.14
    o.highlightRadius=0.45; o.fixedBondLength=55
    c={i:COL[group] for i in atoms}; bc={i:COL[group] for i in bonds}
    d.DrawMolecule(m, highlightAtoms=list(atoms), highlightAtomColors=c, highlightBonds=bonds, highlightBondColors=bc)
    d.FinishDrawing()
    s=d.GetDrawingText(); return s[s.index('<svg'):]

out={}; report=[]
for key,name,smi,formula,group,cond in EX:
    m=Chem.MolFromSmiles(smi); Chem.SanitizeMol(m)
    f=rdMolDescriptors.CalcMolFormula(m)
    g=groups_in(m)
    ok = f==formula and g=={group}
    report.append((key,name,f,sorted(g),ok))
    out[key]={'name':name,'smiles':smi,'formula':f,'condensed':cond,'svg':svg(m,group)}
# worked examples / exercises molecules: verify their groups
EXTRA = {
 'lactic acid (2-hydroxypropanoic acid)':('CC(O)C(=O)O',{'alcohol','acid'}),
 'propanal':('CCC=O',{'aldehyde'}),
 'ethylamine':('CCN',{'amine'}),
 'propanoic acid':('CCC(=O)O',{'acid'}),
 'butanone':('CCC(C)=O',{'ketone'}),
 'methyl propanoate':('CCC(=O)OC',{'ester'}),
 'N-methylethanamide':('CC(=O)NC',{'amide'}),
 'diethyl ether':('CCOCC',{'ether'}),
 'glycine (aminoethanoic acid)':('NCC(=O)O',{'amine','acid'}),
 'propan-1-ol':('CCCO',{'alcohol'}),
}
for n,(smi,exp) in EXTRA.items():
    m=Chem.MolFromSmiles(smi); g=groups_in(m)
    report.append((n,'',rdMolDescriptors.CalcMolFormula(m),sorted(g),g==exp))
# isomer facts used in the lesson
iso=[('CCO','COC'),('CCC=O','CC(C)=O'),('CCC(=O)O','CC(=O)OC')]
for a,b in iso:
    fa,fb=[rdMolDescriptors.CalcMolFormula(Chem.MolFromSmiles(x)) for x in (a,b)]
    report.append((a+' vs '+b,'isomers',fa+'/'+fb,[],fa==fb))
# esterification balance: CH3COOH + CH3CH2OH -> CH3COOCH2CH3 + H2O
from collections import Counter
def atoms(smi):
    m=Chem.AddHs(Chem.MolFromSmiles(smi)); return Counter(a.GetSymbol() for a in m.GetAtoms())
L=atoms('CC(=O)O')+atoms('CCO'); R=atoms('CC(=O)OCC')+atoms('O')
report.append(('esterification','balanced',str(dict(L)),[],L==R))
json.dump(out,open('figs.json','w'),ensure_ascii=False)
for r in report: print(('OK ' if r[-1] else 'FAIL ')+' | '.join(map(str,r[:-1])))
print('ALL OK' if all(r[-1] for r in report) else 'SOME FAILED')
