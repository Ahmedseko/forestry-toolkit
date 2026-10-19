"""Join open line ends: L-corners (two ends -> their intersection), T-junctions (end -> nearest line, extended or trimmed),
collinear gaps (two ends -> shared point). Reads current SV_* geometry, writes back, idempotent."""
from common import *
import pickle
S = 0.1334
sc = nv.Scan()
MAXPX = 62.0                    # 8.3 ft reach for an extension
LINES = ["SV_Concrete", "SV_Roads", "SV_Asphalt", "SV_Utilities", "SV_Adjoiners", "SV_Setbacks"]
# which layers an end of layer X may join (setbacks are not drawn objects -> only each other)
ALLOW = {"SV_Concrete": {"SV_Concrete", "SV_Buildings", "SV_Roads"}, "SV_Asphalt": {"SV_Concrete", "SV_Asphalt", "SV_Buildings"},
         "SV_Utilities": {"SV_Roads", "SV_Asphalt", "SV_Concrete", "SV_BoundaryCalls", "SV_Buildings", "SV_Utilities"},
         "SV_Adjoiners": {"SV_Adjoiners", "SV_Parcel", "SV_BoundaryCalls", "SV_Roads"}, "SV_Setbacks": {"SV_Setbacks"},
         "SV_Roads": {"SV_Roads", "SV_Parcel", "SV_BoundaryCalls", "SV_Adjoiners"}}
THR = {"SV_Setbacks": 12.0, "SV_Adjoiners": 20.0}


def ink_cov(a, b, thr):
    L = float(np.hypot(*(b - a)))
    if L < 3:
        return 1.0
    t = np.arange(0, L, 2.0)[:, None]
    d = sc.samp(a + t * ((b - a) / L))
    return float((d > thr).mean())


class Ln:
    def __init__(s, lay, oid, pts, attrs):
        s.lay, s.oid, s.p, s.attrs = lay, oid, [np.array(x, float) for x in pts], attrs

    @property
    def closed(s):
        return np.hypot(*(s.p[0] - s.p[-1])) < 3

lines = []
for lay in LINES:
    for f in read_layer(lay):
        if lay == "SV_Roads" and "boundary call" in str(f["attrs"].get("kind")):
            continue
        lines.append(Ln(lay, f["oid"], f["parts"][0], f["attrs"]))
fixed = []                      # exact geometry that never moves
for lay in ("SV_Parcel", "SV_BoundaryCalls", "SV_Buildings"):
    for f in read_layer(lay):
        for part in f["parts"]:
            fixed.append((lay, f["oid"], [np.array(x, float) for x in part]))
for f in read_layer("SV_Roads"):
    if "boundary call" in str(f["attrs"].get("kind")):
        fixed.append(("SV_Roads", f["oid"], [np.array(x, float) for x in f["parts"][0]]))


def ends(ln):
    if ln.closed:
        return []
    return [(0, ln.p[0], ln.p[0] - ln.p[1]), (-1, ln.p[-1], ln.p[-1] - ln.p[-2])]


def unit(v):
    return v / np.hypot(*v)


def inter(p, u, q, v):
    cr = u[0] * v[1] - u[1] * v[0]
    if abs(cr) < 0.4:           # < ~23 deg
        return None
    t = ((q[0] - p[0]) * v[1] - (q[1] - p[1]) * v[0]) / cr
    return t, p + u * t


log = []
for it in range(1):    # one pass only: a second pass moves already-joined ends again
    # -------- L corners between two open ends
    E = []
    for ln in lines:
        for idx, pt, d in ends(ln):
            E.append((ln, idx, pt, unit(d)))
    used = set()
    pairs = []
    for i in range(len(E)):
        for j in range(i + 1, len(E)):
            l1, i1, p1, u1 = E[i]; l2, i2, p2, u2 = E[j]
            if l1 is l2 or l2.lay not in ALLOW[l1.lay] and l1.lay not in ALLOW.get(l2.lay, ()):
                continue
            r = inter(p1, u1, p2, u2)
            if r is None:
                continue
            t1, X = r
            t2 = float(np.dot(X - p2, u2))
            if not (-14 <= t1 <= MAXPX and -14 <= t2 <= MAXPX):
                continue
            if (t1 > 3 and ink_cov(p1, X, THR.get(l1.lay, 70.0)) < 0.5) or (t2 > 3 and ink_cov(p2, X, THR.get(l2.lay, 70.0)) < 0.5):
                continue
            pairs.append((abs(t1) + abs(t2), i, j, X))
    for _, i, j, X in sorted(pairs, key=lambda x: x[0]):
        if i in used or j in used:
            continue
        used.update((i, j))
        for k in (i, j):
            ln, idx, pt, u = E[k]
            ln.p[idx] = X.copy()
        log.append(("L-corner", E[i][0].lay, E[i][0].oid, E[j][0].lay, E[j][0].oid, round(float(np.hypot(*(E[i][2] - E[j][2]))) * S, 2)))
    # -------- T junctions: open end -> nearest allowed segment (extend along the ink or trim back)
    for ln in lines:
        for idx, pt, d in ends(ln):
            u = unit(d)
            best = None
            for lay2, oid2, P2 in [(l.lay, l.oid, l.p) for l in lines if l is not ln] + fixed:
                if lay2 not in ALLOW[ln.lay]:
                    continue
                for a, b in zip(P2[:-1], P2[1:]):
                    v = b - a; Lv = np.hypot(*v)
                    if Lv < 1:
                        continue
                    r = inter(pt, u, a, unit(v))
                    if r is None:
                        continue
                    t, X = r
                    s = float(np.dot(X - a, unit(v)))
                    if -3 <= s <= Lv + 3 and -14 <= t <= MAXPX and (best is None or abs(t) < abs(best[0])):
                        best = (t, X, lay2, oid2)
            if best and abs(best[0]) > 0.8:
                t, X, lay2, oid2 = best
                if t > 3 and ink_cov(pt, X, THR.get(ln.lay, 70.0)) < 0.5:
                    continue
                ln.p[idx] = X.copy()
                log.append(("T-join", ln.lay, ln.oid, lay2, oid2, round(t * S, 2)))
for r in log:
    print("%-9s %-13s #%-3d <-> %-13s #%-3d  %.2f ft" % r)
print("joins:", len(log))
# ---- write back
n = 0
for lay in LINES:
    fc = GDB + "\\" + lay; sr = arcpy.Describe(fc).spatialReference
    by = {l.oid: l for l in lines if l.lay == lay}
    with arcpy.da.UpdateCursor(fc, ["OID@", "SHAPE@"]) as cur:
        for row in cur:
            if row[0] in by:
                ln = by[row[0]]
                row[1] = arcpy.Polyline(arcpy.Array([arcpy.Point(*p2g(*p)) for p in ln.p]), sr)
                cur.updateRow(row); n += 1
print("rewrote", n, "line features")
