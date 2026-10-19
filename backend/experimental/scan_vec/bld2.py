from common import *
import faces, match, vec2, pickle, math
from shapely.ops import unary_union
from shapely import affinity
from cent import centered
sc = nv.Scan()
D = pickle.load(open(sp + r"\bld0.pkl", "rb"))
polys, extra = D["polys"], D["extra"]
S2 = 0.1334 ** 2


def simplify(pts, min_edge=9.0, collinear=4.0):
    P = [np.array(p, float) for p in pts]
    if np.allclose(P[0], P[-1]):
        P = P[:-1]
    changed = True
    while changed and len(P) > 3:
        changed = False
        n = len(P)
        for i in range(n):
            a, b, c = P[i - 1], P[i], P[(i + 1) % n]
            v1, v2 = b - a, c - b
            l1, l2 = np.hypot(*v1), np.hypot(*v2)
            if l2 < min_edge and l1 > l2:            # tiny edge b-c: merge b and c into their mid point
                P[i] = (b + c) / 2; del P[(i + 1) % n]; changed = True; break
            turn = abs((math.degrees(math.atan2(v2[1], v2[0]) - math.atan2(v1[1], v1[0])) + 180) % 360 - 180)
            if turn < collinear:                      # b lies on the straight line a-c
                del P[i]; changed = True; break
    return P


def edges_fit(P, thr=90.0):
    """fit a line to every edge (ridge fit on the ink); fall back to the raw edge line"""
    n = len(P); L = []
    for i in range(n):
        a, b = P[i], P[(i + 1) % n]
        f = vec2.fit_guided(sc, a, b, thr, halfw=6, margin=min(8.0, 0.2 * np.hypot(*(b - a))))
        if f is None:
            u = (b - a) / np.hypot(*(b - a)); f = {"o": a, "v": u, "rms": 9.9}
        # represent as point-on-line (nearest to edge midpoint) + direction
        m = (a + b) / 2
        o = f["o"] + f["v"] * np.dot(m - f["o"], f["v"])
        L.append({"o": o, "v": f["v"] / np.hypot(*f["v"]), "len": float(np.hypot(*(b - a))), "rms": f["rms"]})
    return L


def regularize(L, theta0=None, tol=4.0):
    """edges within tol of the dominant orientation (or 90 deg from it) become exactly parallel/perpendicular"""
    ang_ = [math.degrees(math.atan2(l["v"][1], l["v"][0])) % 180.0 for l in L]
    if theta0 is None:
        # dominant orientation mod 90, weighted by edge length (doubled-angle mean on the 90-degree circle)
        w = np.array([l["len"] for l in L]); t = np.radians(np.array(ang_) * 4)
        theta0 = (math.degrees(math.atan2((w * np.sin(t)).sum(), (w * np.cos(t)).sum())) / 4) % 90.0
    out = []
    for l, a in zip(L, ang_):
        d0 = ((a - theta0 + 45) % 90) - 45                 # distance of this edge from the nearest axis (theta0 + k*90)
        if abs(d0) <= tol:
            axis = a - d0
            v = np.array([math.cos(math.radians(axis)), math.sin(math.radians(axis))])
            out.append({**l, "v": v, "reg": True})
        else:
            out.append({**l, "reg": False})
    return out, theta0


def rebuild(L):
    n = len(L); pts = []
    for i in range(n):
        l1, l2 = L[i - 1], L[i]
        x = match.meet(l1, l2)
        if x is None or np.hypot(*(x - l2["o"])) > 400:
            x = l2["o"]
        pts.append(x)
    return pts


def prune(L, min_edge=10.0, merge_off=3.5):
    """drop edges that rebuild to < min_edge px, and merge consecutive parallel edges that are < merge_off px apart"""
    for _ in range(60):
        pts = rebuild(L); n = len(L); done = True
        for i in range(n):
            a, b = pts[i], pts[(i + 1) % n]
            if np.hypot(*(b - a)) < min_edge and n > 3:
                del L[i]; done = False; break
        if not done:
            continue
        for i in range(n):
            l1, l2 = L[i], L[(i + 1) % n]
            cr = abs(l1["v"][0] * l2["v"][1] - l1["v"][1] * l2["v"][0])
            off = abs(np.dot(l2["o"] - l1["o"], np.array([-l1["v"][1], l1["v"][0]])))
            if cr < 0.02 and off < merge_off and n > 3:
                w1, w2 = l1["len"], l2["len"]
                o = (l1["o"] * w1 + (l2["o"]) * w2) / (w1 + w2)
                L[i] = {**l1, "o": o, "len": w1 + w2}
                del L[(i + 1) % n]; done = False; break
        if done:
            break
    return L


def build(poly, theta0=None, reg=True, thr=90.0, min_edge=10.0):
    P = simplify(poly)
    L = edges_fit(P, thr)
    th = None
    if reg:
        L, th = regularize(L, theta0)
    L = prune(L, min_edge=min_edge)
    return rebuild(L), th, len(P)


if __name__ == "__main__":
    res = {}
    print("oid  type     raw->clean verts  theta0   area_sqft")
    for oid, p in polys.items():
        big = len(p) > 20 or oid in (1, 7)
        pts, th, n0 = build(p, reg=True)
        res[oid] = pts
        print("%-3d  %-7s %3d -> %-3d        %s   %.0f" % (oid, "", len(p), len(pts), ("%.2f" % th) if th is not None else "-", Polygon(pts).area * S2))
    ext = []
    for p in extra:
        pts, th, n0 = build(p, reg=True)
        ext.append(pts)
        print("extra  %d -> %d verts, %.0f sqft, theta0 %.2f" % (len(p), len(pts), Polygon(pts).area * S2, th))
    pickle.dump({"res": res, "ext": ext}, open(sp + r"\bld2.pkl", "wb"))
    for name, crop in (("h1", (2300, 1500, 3050, 2250)), ("h2", (2400, 2250, 3050, 2800))):
        qa_native(sc, crop, [np.array(v + [v[0]]) for v in res.values()] + [np.array(v + [v[0]]) for v in ext], sp + "\\b2_%s.png" % name, zoom=1.6, w=1)
