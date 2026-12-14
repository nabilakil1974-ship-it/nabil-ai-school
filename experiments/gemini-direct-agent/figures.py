"""Exact scientific figures drawn by code (free), each checked before it is drawn.

kinds:
  molecule  {smiles, name?}                       RDKit: impossible structures are refused; formula computed
  reaction  {reactants:[smiles], products:[smiles], coefficients?:[ints]}   refused unless atoms balance
  plot      {expr, xmin, xmax, xlabel?, ylabel?, title?, marks?:[{x, label}]}   values computed from the expression
  geometry  {points:{A:[x,y]}, segments:[[A,B]], circles:[{c:A, r}], right_angles:[[A,B,C]], labels?,
             parallel:[[[A,B],[C,D]]] (checked, marked with arrows), angles:[{at:B, from:A, to:C, label:"65°"|"x"}] (a degree
             value is checked against the coordinates within 1°)}
            right angles claimed are checked numerically
  lesson_fig {svg, vb}                            a figure of the platform lesson itself (already in the library)
  illustration {prompt}                           paid image model: locked unless NABIL_IMAGE_API=on (see images.py)
Every figure returns {ok, svg, vb, caption, checks:[...]} or {ok: False, error}.
"""
from __future__ import annotations

import ast
import math
import re
from collections import Counter
from typing import Any, Dict, List

MAX_SVG = 200_000


class FigureError(ValueError):
    pass


# ---------------- chemistry ----------------
def _mol(smiles: str):
    from rdkit import Chem
    from rdkit import RDLogger
    RDLogger.DisableLog("rdApp.*")
    m = Chem.MolFromSmiles(str(smiles or "").strip())  # sanitizes: wrong valences, bad rings → None
    if m is None:
        raise FigureError("تركيب كيميائي غير صالح: " + str(smiles)[:60])
    return m


def _formula(m) -> str:
    from rdkit.Chem.rdMolDescriptors import CalcMolFormula
    return CalcMolFormula(m)


def _atoms(m) -> Counter:
    from rdkit import Chem
    mh = Chem.AddHs(m)
    return Counter(a.GetSymbol() for a in mh.GetAtoms())


CHALK = {6: (0.957, 0.969, 0.933), 1: (0.957, 0.969, 0.933), 8: (1, .75, .75), 7: (.75, .85, 1), 17: (.75, 1, .75),
         35: (1, .8, .6), 9: (.8, 1, .8), 16: (1, .95, .6), 53: (.9, .75, 1), -1: (0.957, 0.969, 0.933)}
# functional groups, most specific first; the atoms marked :1 are coloured on the board
GROUPS = [("anhydride", "[CX3:1](=[O:1])[OX2:1][CX3:1]=[O:1]"), ("acyl chloride", "[CX3:1](=[O:1])[Cl:1]"),
          ("ester", "[CX3:1](=[O:1])[OX2:1][#6]"), ("carboxylic acid", "[CX3:1](=[O:1])[OX2H1:1]"), ("amide", "[CX3:1](=[O:1])[NX3:1]"),
          ("aldehyde", "[CX3;H1,H2:1](=[O:1])"), ("ketone", "[#6][CX3:1](=[O:1])[#6]"), ("amine", "[NX3;!$(NC=O):1]"),
          ("alcohol", "[CX4][OX2H:1]"), ("phenol", "c[OX2H:1]"), ("ether", "[#6;!$(C=O)][OX2:1][#6;!$(C=O)]"),
          ("alkyne", "[CX2:1]#[CX2:1]"), ("alkene", "[CX3:1]=[CX3:1]"), ("halide", "[#6][F,Cl,Br,I:1]")]
GCOL = {"alcohol": (1, .45, .45, .55), "phenol": (1, .45, .45, .55), "ether": (1, .7, .3, .55), "aldehyde": (.3, .9, .75, .5),
        "ketone": (.3, .9, .75, .5), "amine": (.8, .55, 1, .55), "alkene": (1, .9, .3, .5), "alkyne": (1, .9, .3, .5), "halide": (.5, 1, .5, .5)}


def functional_groups(m):
    from rdkit import Chem
    taken, cols, found = set(), {}, []
    for g, sm in GROUPS:
        patt = Chem.MolFromSmarts(sm)
        mk = [a.GetIdx() for a in patt.GetAtoms() if a.GetAtomMapNum() == 1]
        for t in m.GetSubstructMatches(patt):
            at = {t[i] for i in mk}
            if at & taken:
                continue
            taken |= at
            found.append(g)
            for i in at:
                cols[i] = GCOL.get(g, (.45, .7, 1, .55))
    return cols, sorted(set(found), key=[g for g, _ in GROUPS].index)


def _chalk(o) -> None:
    o.clearBackground = False
    o.bondLineWidth = 2
    o.updateAtomPalette(CHALK)


def _svg_mol(m, w=520, h=300) -> str:
    from rdkit import Chem
    from rdkit.Chem import AllChem
    from rdkit.Chem.Draw import rdMolDraw2D
    m = Chem.Mol(m)
    cols, _ = functional_groups(m)
    for a in m.GetAtoms():                          # condensed carbons, as in the book: CH3, CH2
        if a.GetSymbol() == "C" and not a.GetIsAromatic():
            n = a.GetTotalNumHs()
            a.SetProp("atomLabel", "C" + ("H" if n else "") + (f"<sub>{n}</sub>" if n > 1 else ""))
    AllChem.Compute2DCoords(m)
    bonds = {b.GetIdx(): cols[b.GetBeginAtomIdx()] for b in m.GetBonds() if b.GetBeginAtomIdx() in cols and b.GetEndAtomIdx() in cols}
    d = rdMolDraw2D.MolDraw2DSVG(w, h)
    o = d.drawOptions()
    _chalk(o)
    o.highlightRadius = 0.45
    d.DrawMolecule(m, highlightAtoms=list(cols), highlightAtomColors=cols, highlightBonds=list(bonds), highlightBondColors=bonds)
    d.FinishDrawing()
    return d.GetDrawingText()


def molecule(spec: Dict[str, Any]) -> Dict[str, Any]:
    m = _mol(spec.get("smiles"))
    f = _formula(m)
    name = str(spec.get("name") or "").strip()
    _, groups = functional_groups(m)
    return {"ok": True, "kind": "molecule", "svg": _svg_mol(m), "vb": [520, 300], "caption": (name + " — " if name else "") + f,
            "groups": groups, "checks": ["valid structure (RDKit sanitization)", "formula " + f, "groups: " + (", ".join(groups) or "none")]}


def reaction(spec: Dict[str, Any]) -> Dict[str, Any]:
    from rdkit.Chem import AllChem
    from rdkit.Chem.Draw import rdMolDraw2D
    rs, ps = list(spec.get("reactants") or []), list(spec.get("products") or [])
    if not rs or not ps:
        raise FigureError("التفاعل ناقص: لازم متفاعلات ونواتج.")
    coef = list(spec.get("coefficients") or [1] * (len(rs) + len(ps)))
    if len(coef) != len(rs) + len(ps) or any(not isinstance(c, int) or c < 1 or c > 20 for c in coef):
        raise FigureError("معاملات التفاعل غير صالحة.")
    left, right = Counter(), Counter()
    for s, c in zip(rs, coef[:len(rs)]):
        for k, v in _atoms(_mol(s)).items():
            left[k] += v * c
    for s, c in zip(ps, coef[len(rs):]):
        for k, v in _atoms(_mol(s)).items():
            right[k] += v * c
    if left != right:
        diff = {k: left[k] - right[k] for k in set(left) | set(right) if left[k] != right[k]}
        raise FigureError("التفاعل غير موزون: " + ", ".join(f"{k} {v:+d}" for k, v in sorted(diff.items())))
    rxn = AllChem.ReactionFromSmarts(".".join(rs) + ">>" + ".".join(ps), useSmiles=True)
    d = rdMolDraw2D.MolDraw2DSVG(900, 260)
    _chalk(d.drawOptions())
    d.DrawReaction(rxn)
    d.FinishDrawing()
    eq = " + ".join((f"{c} " if c > 1 else "") + _formula(_mol(s)) for s, c in zip(rs, coef)) + " → " + \
         " + ".join((f"{c} " if c > 1 else "") + _formula(_mol(s)) for s, c in zip(ps, coef[len(rs):]))
    return {"ok": True, "kind": "reaction", "svg": d.GetDrawingText(), "vb": [900, 260], "caption": eq,
            "checks": ["all structures valid", "atoms balanced: " + ", ".join(f"{k}{v}" for k, v in sorted(left.items()))]}


# ---------------- plots ----------------
_FUNCS = {"sin": math.sin, "cos": math.cos, "tan": math.tan, "exp": math.exp, "log": math.log, "ln": math.log,
          "sqrt": math.sqrt, "abs": abs, "log10": math.log10}
_CONST = {"pi": math.pi, "e": math.e}
_OPS = (ast.Expression, ast.BinOp, ast.UnaryOp, ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow, ast.USub, ast.UAdd,
        ast.Call, ast.Name, ast.Load, ast.Constant)


def _compile_expr(expr: str):
    src = str(expr or "").replace("^", "**").replace("×", "*").replace("−", "-").strip()
    if not src or len(src) > 200:
        raise FigureError("عبارة الدالة فارغة أو طويلة.")
    tree = ast.parse(src, mode="eval")
    for node in ast.walk(tree):
        if not isinstance(node, _OPS):
            raise FigureError("عبارة غير مسموحة في الرسم: " + type(node).__name__)
        if isinstance(node, ast.Name) and node.id not in _FUNCS and node.id not in _CONST and node.id != "x":
            raise FigureError("رمز غير معروف في الدالة: " + node.id)
        if isinstance(node, ast.Call) and not (isinstance(node.func, ast.Name) and node.func.id in _FUNCS):
            raise FigureError("دالة غير مسموحة.")
        if isinstance(node, ast.Constant) and not isinstance(node.value, (int, float)):
            raise FigureError("قيمة غير رقمية.")
    code = compile(tree, "<expr>", "eval")

    def f(x):
        try:
            return float(eval(code, {"__builtins__": {}}, {**_FUNCS, **_CONST, "x": x}))
        except (ValueError, ZeroDivisionError, OverflowError):
            return float("nan")
    return f


def plot(spec: Dict[str, Any]) -> Dict[str, Any]:
    import io
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    f = _compile_expr(spec.get("expr"))
    a, b = float(spec.get("xmin", -5)), float(spec.get("xmax", 5))
    if not (a < b) or b - a > 1e6:
        raise FigureError("مجال الرسم غير صالح.")
    xs = [a + (b - a) * i / 600 for i in range(601)]
    ys = [f(x) for x in xs]
    finite = [y for y in ys if math.isfinite(y)]
    if len(finite) < 20:
        raise FigureError("الدالة غير معرّفة على معظم المجال.")
    lo, hi = sorted(finite)[len(finite) // 50], sorted(finite)[-len(finite) // 50 - 1]
    pad = (hi - lo) * 0.15 or 1
    ys = [y if math.isfinite(y) and lo - 3 * pad <= y <= hi + 3 * pad else float("nan") for y in ys]
    fig, ax = plt.subplots(figsize=(6.4, 4.2), dpi=100)
    ax.plot(xs, ys, lw=2.4, color="#1f5fbf")
    ax.axhline(0, color="#555", lw=0.8)
    ax.axvline(0, color="#555", lw=0.8) if a < 0 < b else None
    ax.set_ylim(lo - pad, hi + pad)
    ax.grid(alpha=0.3)
    checks = []
    for mk in (spec.get("marks") or [])[:6]:
        x0 = float(mk.get("x"))
        y0 = f(x0)
        if math.isfinite(y0):
            ax.plot([x0], [y0], "o", color="#c0392b")
            ax.annotate(str(mk.get("label") or f"({x0:g}, {y0:.3g})")[:40], (x0, y0), xytext=(8, 8), textcoords="offset points", fontsize=10)
            checks.append(f"f({x0:g}) = {y0:.4g} computed")
    ax.set_xlabel(str(spec.get("xlabel") or "x")[:60])
    ax.set_ylabel(str(spec.get("ylabel") or "y")[:60])
    if spec.get("title"):
        ax.set_title(str(spec["title"])[:80])
    fig.tight_layout()
    buf = io.StringIO()
    fig.savefig(buf, format="svg")
    plt.close(fig)
    svg = re.sub(r"^.*?(<svg)", r"\1", buf.getvalue(), flags=re.S)
    return {"ok": True, "kind": "plot", "svg": svg, "vb": [640, 420], "caption": "y = " + str(spec.get("expr")),
            "checks": ["values computed from y = " + str(spec.get("expr"))] + checks}


# ---------------- geometry ----------------
def _esc(s: str) -> str:
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def geometry(spec: Dict[str, Any]) -> Dict[str, Any]:
    pts = {str(k)[:4]: (float(v[0]), float(v[1])) for k, v in (spec.get("points") or {}).items()}
    if not pts or len(pts) > 20:
        raise FigureError("نقاط الشكل ناقصة.")
    checks = []
    for a, b, c in (spec.get("right_angles") or []):
        if a not in pts or b not in pts or c not in pts:
            raise FigureError("زاوية قائمة على نقطة غير موجودة.")
        u = (pts[a][0] - pts[b][0], pts[a][1] - pts[b][1])
        v = (pts[c][0] - pts[b][0], pts[c][1] - pts[b][1])
        cosang = (u[0] * v[0] + u[1] * v[1]) / ((math.hypot(*u) * math.hypot(*v)) or 1)
        if abs(cosang) > 0.01:
            raise FigureError(f"الزاوية {a}{b}{c} مش قائمة بالإحداثيات المعطاة.")
        checks.append(f"angle {a}{b}{c} = 90° checked")
    for pr in (spec.get("parallel") or [])[:6]:
        (a, b), (c, d) = pr[0], pr[1]
        if not all(x in pts for x in (a, b, c, d)):
            raise FigureError("متوازيان على نقطة غير موجودة.")
        u = (pts[b][0] - pts[a][0], pts[b][1] - pts[a][1]); v = (pts[d][0] - pts[c][0], pts[d][1] - pts[c][1])
        if abs(u[0] * v[1] - u[1] * v[0]) > 0.01 * math.hypot(*u) * math.hypot(*v):
            raise FigureError(f"({a}{b}) و ({c}{d}) مش متوازيين بالإحداثيات المعطاة.")
        checks.append(f"({a}{b}) ∥ ({c}{d}) checked")
    for an in (spec.get("angles") or [])[:10]:
        a, b, c = an.get("from"), an.get("at"), an.get("to")
        if not all(x in pts for x in (a, b, c)):
            raise FigureError("زاوية على نقطة غير موجودة.")
        m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*°?\s*$", str(an.get("label") or ""))
        if m:
            u = (pts[a][0] - pts[b][0], pts[a][1] - pts[b][1]); v = (pts[c][0] - pts[b][0], pts[c][1] - pts[b][1])
            real = math.degrees(math.acos(max(-1, min(1, (u[0] * v[0] + u[1] * v[1]) / ((math.hypot(*u) * math.hypot(*v)) or 1)))))
            if abs(real - float(m.group(1))) > 1.0:
                raise FigureError(f"الزاوية {a}{b}{c} مكتوب {m.group(1)}° بس بالرسمة {real:.0f}°.")
            checks.append(f"angle {a}{b}{c} = {m.group(1)}° checked")
    xs = [p[0] for p in pts.values()] + [pts[c["c"]][0] + s * float(c["r"]) for c in spec.get("circles") or [] if c.get("c") in pts for s in (-1, 1)]
    ys = [p[1] for p in pts.values()] + [pts[c["c"]][1] + s * float(c["r"]) for c in spec.get("circles") or [] if c.get("c") in pts for s in (-1, 1)]
    minx, maxx, miny, maxy = min(xs), max(xs), min(ys), max(ys)
    span = max(maxx - minx, maxy - miny) or 1
    k = 360 / span
    W, H = int((maxx - minx) * k) + 80, int((maxy - miny) * k) + 80
    X = lambda x: 40 + (x - minx) * k
    Y = lambda y: H - 40 - (y - miny) * k   # mathematical y axis points up
    parts = []
    for c in spec.get("circles") or []:
        if c.get("c") in pts:
            parts.append(f'<circle cx="{X(pts[c["c"]][0]):.1f}" cy="{Y(pts[c["c"]][1]):.1f}" r="{float(c["r"]) * k:.1f}" fill="none" stroke="#1e63d6" stroke-width="2.5"/>')
    for s in spec.get("segments") or []:
        a, b = s[0], s[1]
        if a in pts and b in pts:
            parts.append(f'<line x1="{X(pts[a][0]):.1f}" y1="{Y(pts[a][1]):.1f}" x2="{X(pts[b][0]):.1f}" y2="{Y(pts[b][1]):.1f}" stroke="#0b3d5c" stroke-width="2.5"/>')
    for a, b, c in (spec.get("right_angles") or []):
        ux, uy = pts[a][0] - pts[b][0], pts[a][1] - pts[b][1]
        vx, vy = pts[c][0] - pts[b][0], pts[c][1] - pts[b][1]
        lu, lv = math.hypot(ux, uy), math.hypot(vx, vy)
        q = 14 / k
        p1 = (pts[b][0] + ux / lu * q, pts[b][1] + uy / lu * q)
        p3 = (pts[b][0] + vx / lv * q, pts[b][1] + vy / lv * q)
        p2 = (p1[0] + vx / lv * q, p1[1] + vy / lv * q)
        parts.append(f'<path d="M{X(p1[0]):.1f} {Y(p1[1]):.1f} L{X(p2[0]):.1f} {Y(p2[1]):.1f} L{X(p3[0]):.1f} {Y(p3[1]):.1f}" fill="none" stroke="#e53935" stroke-width="2"/>')
    for pr in (spec.get("parallel") or [])[:6]:                  # the usual arrow marks on parallel lines
        for (a, b) in pr[:2]:
            mx, my = (X(pts[a][0]) + X(pts[b][0])) / 2, (Y(pts[a][1]) + Y(pts[b][1])) / 2
            dx, dy = X(pts[b][0]) - X(pts[a][0]), Y(pts[b][1]) - Y(pts[a][1]); l = math.hypot(dx, dy) or 1
            ux, uy, nx, ny = dx / l, dy / l, -dy / l, dx / l
            parts.append(f'<path d="M{mx - 8 * ux + 6 * nx:.1f} {my - 8 * uy + 6 * ny:.1f} L{mx:.1f} {my:.1f} L{mx - 8 * ux - 6 * nx:.1f} {my - 8 * uy - 6 * ny:.1f}" fill="none" stroke="#0b3d5c" stroke-width="2.2"/>')
    for an in (spec.get("angles") or [])[:10]:                  # an arc at the vertex with its measure (or its letter)
        a, b, c = an["from"], an["at"], an["to"]
        bx, by = X(pts[b][0]), Y(pts[b][1])
        t1 = math.atan2(Y(pts[a][1]) - by, X(pts[a][0]) - bx); t2 = math.atan2(Y(pts[c][1]) - by, X(pts[c][0]) - bx)
        d = (t2 - t1 + math.pi) % (2 * math.pi) - math.pi
        r = 26
        x1, y1 = bx + r * math.cos(t1), by + r * math.sin(t1); x2, y2 = bx + r * math.cos(t1 + d), by + r * math.sin(t1 + d)
        parts.append(f'<path d="M{x1:.1f} {y1:.1f} A{r} {r} 0 0 {1 if d > 0 else 0} {x2:.1f} {y2:.1f}" fill="none" stroke="#e53935" stroke-width="2"/>')
        tm = t1 + d / 2
        parts.append(f'<text x="{bx + 46 * math.cos(tm):.1f}" y="{by + 46 * math.sin(tm) + 6:.1f}" font-size="16" fill="#e53935" text-anchor="middle" font-family="sans-serif">{_esc(str(an.get("label") or "")[:10])}</text>')
    for name, (x, y) in pts.items():
        parts.append(f'<circle cx="{X(x):.1f}" cy="{Y(y):.1f}" r="3.5" fill="#e53935"/>')
        parts.append(f'<text x="{X(x) + 8:.1f}" y="{Y(y) - 8:.1f}" font-size="18" fill="#0b3d5c" font-family="sans-serif">{_esc(name)}</text>')
    for lab in (spec.get("labels") or [])[:12]:
        parts.append(f'<text x="{X(float(lab["x"])):.1f}" y="{Y(float(lab["y"])):.1f}" font-size="16" fill="#2e7d32" font-family="sans-serif">{_esc(str(lab.get("text"))[:30])}</text>')
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}">' + "".join(parts) + "</svg>"
    return {"ok": True, "kind": "geometry", "svg": svg, "vb": [W, H], "caption": str(spec.get("caption") or "")[:120],
            "checks": checks or ["drawn from the given coordinates"]}


def lesson_fig(spec: Dict[str, Any]) -> Dict[str, Any]:
    svg, vb = str(spec.get("svg") or ""), spec.get("vb") or [660, 440]
    if not svg or len(svg) > MAX_SVG or re.search(r"<script|on\w+=|javascript:", svg, re.I):
        raise FigureError("رسم الدرس غير صالح.")
    return {"ok": True, "kind": "lesson_fig", "svg": svg, "vb": vb, "caption": str(spec.get("caption") or ""), "checks": ["figure of the platform lesson"]}


RENDERERS = {"molecule": molecule, "reaction": reaction, "plot": plot, "geometry": geometry, "lesson_fig": lesson_fig}


def render(spec: Dict[str, Any]) -> Dict[str, Any]:
    kind = str((spec or {}).get("kind") or "")
    if kind == "illustration":
        return {"ok": False, "kind": kind, "error": "locked", "message": "الصور التوضيحية الاحترافية مقفولة حالياً."}
    fn = RENDERERS.get(kind)
    if not fn:
        return {"ok": False, "kind": kind, "error": "unknown kind"}
    try:
        out = fn(spec)
    except FigureError as exc:
        return {"ok": False, "kind": kind, "error": "invalid", "message": str(exc)}
    except Exception as exc:  # a figure never breaks the lesson
        return {"ok": False, "kind": kind, "error": "failed", "message": type(exc).__name__}
    if len(out["svg"]) > MAX_SVG:
        return {"ok": False, "kind": kind, "error": "too large"}
    return out
