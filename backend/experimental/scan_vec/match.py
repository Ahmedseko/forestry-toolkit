"""Match rough guide polylines/polygons to atlas lines and rebuild exact geometry from them."""
import json, math, numpy as np
import atlas, vec2
from vec2 import ang, adiff

import os
_A = json.load(open(os.environ.get("ATLAS_JSON", atlas.OUT)))
P0 = np.array([l["p"] for l in _A]); Q0 = np.array([l["q"] for l in _A])
LEN = np.array([l["len"] for l in _A]); V = (Q0 - P0) / LEN[:, None]
ANG = np.array([l["ang"] for l in _A]); COVER = np.array([l["cover"] for l in _A]); IDS = np.array([l["id"] for l in _A])
NRM = np.c_[-V[:, 1], V[:, 0]]


def line_obj(i):
    return {"id": int(IDS[i]), "o": P0[i].copy(), "v": V[i].copy(), "t0": 0.0, "t1": float(LEN[i]), "idx": int(i)}


def candidates(p, q, ang_tol=4.0, dist_tol=14.0, min_ov=0.35):
    p = np.asarray(p, float); q = np.asarray(q, float)
    L = float(np.hypot(*(q - p)))
    if L < 4:
        return []
    ga = ang((q - p) / L)
    da = np.abs((ANG - ga) % 180.0); da = np.minimum(da, 180.0 - da)
    tol = ang_tol if L >= 120 else ang_tol + 4.0 * (120 - L) / 120
    idx = np.where(da <= tol)[0]
    if not len(idx):
        return []
    n_ = NRM[idx]
    dp = np.abs(((p - P0[idx]) * n_).sum(1)); dq = np.abs(((q - P0[idx]) * n_).sum(1)); dm = np.abs((((p + q) / 2) - P0[idx]) * n_).sum(1) if False else np.abs(((((p + q) / 2) - P0[idx]) * n_).sum(1))
    md = (dp + dq + dm) / 3
    sp = ((p - P0[idx]) * V[idx]).sum(1); sq = ((q - P0[idx]) * V[idx]).sum(1)
    lo, hi = np.minimum(sp, sq), np.maximum(sp, sq)
    ov = np.maximum(0, np.minimum(hi, LEN[idx]) - np.maximum(lo, 0))
    ok = (md <= dist_tol) & (ov >= min_ov * min(L, 400.0))
    out = []
    for k in np.where(ok)[0]:
        i = idx[k]
        out.append((float(ov[k] * COVER[i] - 6 * md[k]), int(i), float(md[k]), float(ov[k] / L)))
    out.sort(reverse=True)
    return out


def meet(l1, l2):
    cr = l1["v"][0] * l2["v"][1] - l1["v"][1] * l2["v"][0]
    if abs(cr) < 1e-6:
        return None
    t = ((l2["o"][0] - l1["o"][0]) * l2["v"][1] - (l2["o"][1] - l1["o"][1]) * l2["v"][0]) / cr
    return l1["o"] + l1["v"] * t


def proj_t(l, pt):
    return float(np.dot(np.asarray(pt, float) - l["o"], l["v"]))


def refine(sc, guide, closed=False, thr=90.0, ang_tol=4.0, dist_tol=14.0, ext=40.0, no_extend=False):
    """returns dict(points, ids, flags). guide: list of (x,y) native px"""
    G = [np.asarray(p, float) for p in guide]
    if closed and not np.allclose(G[0], G[-1]):
        G.append(G[0].copy())
    n = len(G) - 1
    segline = []
    flags = []
    for i in range(n):
        c = candidates(G[i], G[i + 1], ang_tol, dist_tol)
        if c:
            segline.append(line_obj(c[0][1]))
            if len(c) > 1 and c[1][0] > 0.8 * c[0][0] and abs(c[1][2] - c[0][2]) > 2.5:
                flags.append("seg%d ambiguous: lines %d/%d" % (i, IDS[c[0][1]], IDS[c[1][1]]))
        else:
            f = vec2.fit_guided(sc, G[i], G[i + 1], thr)
            if f is not None:
                L = float(np.hypot(*(G[i + 1] - G[i])))
                lo = {"id": -1, "o": f["o"] + f["v"] * 0, "v": f["v"], "t0": 0.0, "t1": L, "idx": -1}
                # f["o"] is the point at t=0 == guide start projected; keep that parametrisation
                segline.append(lo)
                flags.append("seg%d ridge-fit (no atlas line)" % i)
            else:
                segline.append(None)
                flags.append("seg%d UNFITTED" % i)
    # merge consecutive segments that sit on the same atlas line
    verts = [G[0]]
    lines = []
    for i in range(n):
        if lines and segline[i] is not None and lines[-1] is not None and segline[i]["id"] == lines[-1]["id"] and segline[i]["id"] != -1:
            verts[-1] = G[i + 1]
            continue
        lines.append(segline[i])
        verts.append(G[i + 1])
    m = len(lines)
    if closed and m > 1 and lines[0] is not None and lines[-1] is not None and lines[0]["id"] == lines[-1]["id"] and lines[0]["id"] != -1:
        # first and last segment are the same line: fold
        lines.pop(); verts.pop(); m -= 1
        verts[0] = verts[-1] if False else verts[0]
    out = []

    def proj(l, pt):
        return l["o"] + l["v"] * np.dot(np.asarray(pt, float) - l["o"], l["v"]) if l is not None else np.asarray(pt, float)

    def corner(l1, l2, pt):
        if l1 is None or l2 is None:
            return proj(l1 if l2 is None else l2, pt)
        if adiff(ang(l1["v"]), ang(l2["v"])) < 5.0:
            return (proj(l1, pt) + proj(l2, pt)) / 2
        x = meet(l1, l2)
        if x is None or np.hypot(*(x - pt)) > 80:
            flags.append("corner far from guide: %.0f px" % (np.hypot(*(x - pt)) if x is not None else -1))
            return (proj(l1, pt) + proj(l2, pt)) / 2
        return x

    if closed:
        for k in range(m):
            out.append(corner(lines[k - 1], lines[k], verts[k] if k < len(verts) else verts[0]))
        out.append(out[0].copy())
    else:
        out.append(proj(lines[0], verts[0]))
        for k in range(1, m):
            out.append(corner(lines[k - 1], lines[k], verts[k]))
        out.append(proj(lines[-1], verts[m]))
        if not no_extend:
            for end in (0, -1):
                l = lines[end]
                if l is None or l["id"] == -1:
                    continue
                pt = out[end]; other = out[1] if end == 0 else out[-2]
                t = proj_t(l, pt); to = proj_t(l, other)
                low = t < to       # the end lies on the low-t side
                e = l["t0"] if low else l["t1"]
                if (low and t < e - 60) or ((not low) and t > e + 60):
                    pass                                   # guide runs well past the ink: probably meets another line; junction step decides
                elif abs(t - e) <= ext or (low and t < e) or ((not low) and t > e):
                    pt = l["o"] + l["v"] * e
                    out[end] = pt
    return {"points": [tuple(map(float, p)) for p in out], "ids": [l["id"] if l else None for l in lines], "flags": flags, "lines": lines}


def chain(sc, ids, thr=90.0, follow=True, maxgap=14, cap=120):
    """polyline from an explicit, ordered list of atlas line ids (traversal order).

    corners = intersections of consecutive lines (near-parallel: mean projection);
    the two free ends are the far extent ends of the first/last line, then extended along the ink.
    """
    L = [line_obj(int(i) - 1) for i in ids]
    assert all(int(l["id"]) == int(i) for l, i in zip(L, ids)), "id/index mismatch"

    def proj(l, pt):
        return l["o"] + l["v"] * np.dot(pt - l["o"], l["v"])

    corners = []
    for a, b in zip(L[:-1], L[1:]):
        mid = (a["o"] + a["v"] * a["t1"] + b["o"] + b["v"] * b["t0"]) / 2   # rough: used only as a fallback location
        if adiff(ang(a["v"]), ang(b["v"])) < 5.0:
            # collinear pieces: join at the midpoint of the gap between the nearer extent ends
            ea = [a["o"] + a["v"] * a["t0"], a["o"] + a["v"] * a["t1"]]; eb = [b["o"] + b["v"] * b["t0"], b["o"] + b["v"] * b["t1"]]
            pa, pb = min(((x, y) for x in ea for y in eb), key=lambda xy: np.hypot(*(xy[0] - xy[1])))
            m = (pa + pb) / 2
            corners.append((proj(a, m) + proj(b, m)) / 2)
        else:
            x = meet(a, b)
            corners.append(x if x is not None else mid)
    first, last = L[0], L[-1]

    def far_end(l, ref):
        e = [l["o"] + l["v"] * l["t0"], l["o"] + l["v"] * l["t1"]]
        return max(range(2), key=lambda k: np.hypot(*(e[k] - ref))), e

    if len(L) == 1:
        e = [first["o"] + first["v"] * first["t0"], first["o"] + first["v"] * first["t1"]]
        pts = [e[0], e[1]]
        ends = [(first, 0), (first, 1)]
    else:
        k0, e0 = far_end(first, corners[0]); k1, e1 = far_end(last, corners[-1])
        pts = [e0[k0]] + corners + [e1[k1]]
        ends = [(first, k0), (last, k1)]
    if follow:
        for which, (l, k) in zip((0, -1), ends):
            t = proj_t(l, pts[which])
            outward = -1 if k == 0 else 1
            te = vec2.find_end(sc, l, t, outward, thr, maxgap, cap)
            pts[which] = l["o"] + l["v"] * te
    return {"points": [tuple(map(float, p)) for p in pts], "ids": list(map(int, ids)), "flags": [], "lines": L}
