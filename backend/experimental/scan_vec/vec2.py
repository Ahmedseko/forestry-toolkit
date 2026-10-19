"""Guided vectorization at native 300 dpi: refine rough polylines/polygons onto the drawn ink."""
import math, numpy as np
import nv
from nv import fit_segment, intersect


def ang(v):
    return math.degrees(math.atan2(v[1], v[0]))


def adiff(a, b):  # undirected angle difference, 0..90
    d = abs((a - b) % 180.0)
    return min(d, 180.0 - d)


def fit_guided(sc, p, q, thr, halfw=16, margin=8):
    """two passes: coarse (wide search) then fine (narrow, re-centred on the first fit)"""
    f1 = fit_segment(sc, p, q, halfw=halfw, step=3.0, thr=thr, margin=margin, minfrac=0.2)
    if f1 is None:
        return None
    o, v = f1["o"], f1["v"]
    p2 = o + v * np.dot(np.asarray(p, float) - o, v)
    q2 = o + v * np.dot(np.asarray(q, float) - o, v)
    f2 = fit_segment(sc, p2, q2, halfw=5, step=2.0, thr=thr, margin=margin, minfrac=0.2)
    return f2 or f1


def ink_along(sc, o, v, t0, t1, thr, half=1.5):
    ts = np.arange(t0, t1 + 1e-9, 1.0)
    n = np.array([-v[1], v[0]])
    best = None
    for off in (-half, 0.0, half):
        d = sc.samp(o + (ts[:, None]) * v + off * n)
        best = d if best is None else np.maximum(best, d)
    return ts, best > thr


def find_end(sc, line, t_guess, outward, thr, maxgap=8, cap=45):
    """t of the true stroke end near t_guess; outward=+1 if the end lies at larger t."""
    o, v = line["o"], line["v"]
    lo, hi = (t_guess - cap, t_guess + cap)
    ts, ink = ink_along(sc, o, v, lo, hi, thr)
    if not ink.any():
        return t_guess
    idx = np.where(ink)[0]
    g = int(round(t_guess - lo))
    if outward > 0:
        # last ink position reachable from the guess without a gap > maxgap, otherwise nearest ink inside
        near = idx[np.abs(idx - g) == np.abs(idx - g).min()][0]
        j = near
        while True:
            nxt = idx[(idx > j) & (idx <= j + maxgap + 1)]
            if not len(nxt):
                break
            j = nxt.max()
        return float(ts[j])
    near = idx[np.abs(idx - g) == np.abs(idx - g).min()][0]
    j = near
    while True:
        nxt = idx[(idx < j) & (idx >= j - maxgap - 1)]
        if not len(nxt):
            break
        j = nxt.min()
    return float(ts[j])


def merge_collinear(sc, pts, segs, thr, tol_deg=2.5, tol_rms=0.9):
    """merge consecutive guide segments whose fitted lines are (nearly) one straight line"""
    pts = [np.asarray(p, float) for p in pts]
    i = 0
    while i < len(segs) - 1:
        a, b = segs[i], segs[i + 1]
        if a is None or b is None:
            i += 1
            continue
        if adiff(ang(a["v"]), ang(b["v"])) <= tol_deg:
            m = fit_guided(sc, pts[i], pts[i + 2], thr)
            if m is not None and m["rms"] <= max(tol_rms, 1.4 * max(a["rms"], b["rms"])):
                segs[i:i + 2] = [m]
                del pts[i + 1]
                continue
        i += 1
    return pts, segs


def refine_polyline(sc, guide, thr=90.0, closed=False, maxgap=8, halfw=16, merge=True, ends=True):
    """guide: list of (x,y) native px. Returns dict(points, segs, report)."""
    G = [np.asarray(p, float) for p in guide]
    if closed and not np.allclose(G[0], G[-1]):
        G.append(G[0].copy())
    segs = [fit_guided(sc, G[i], G[i + 1], thr, halfw=halfw) for i in range(len(G) - 1)]
    if merge and not closed:
        G, segs = merge_collinear(sc, G, segs, thr)
    n = len(segs)
    out = []
    unfit = sum(s is None for s in segs)

    def proj(s, pt):
        o, v = s["o"], s["v"]
        return o + v * np.dot(pt - o, v)

    def meet(s1, s2, pt):
        if s1 is None or s2 is None:
            s = s1 if s2 is None else s2
            return proj(s, pt) if s is not None else pt
        if adiff(ang(s1["v"]), ang(s2["v"])) < 6.0:
            return (proj(s1, pt) + proj(s2, pt)) / 2
        x = intersect(s1, s2)
        return x if x is not None and np.hypot(*(x - pt)) < 60 else (proj(s1, pt) + proj(s2, pt)) / 2

    if closed:
        for k in range(n):
            out.append(meet(segs[k - 1], segs[k], G[k]))
        out.append(out[0].copy())
    else:
        s0, sn = segs[0], segs[-1]
        out.append(proj(s0, G[0]) if s0 else G[0])
        for k in range(1, n):
            out.append(meet(segs[k - 1], segs[k], G[k]))
        out.append(proj(sn, G[-1]) if sn else G[-1])
        if ends:  # move the two free ends to the true stroke ends
            if s0:
                v = s0["v"]; t = float(np.dot(out[0] - s0["o"], v))
                t_in = float(np.dot(out[1] - s0["o"], v))
                te = find_end(sc, s0, t, -1 if t < t_in else 1, thr, maxgap)
                out[0] = s0["o"] + v * te
            if sn:
                v = sn["v"]; t = float(np.dot(out[-1] - sn["o"], v))
                t_in = float(np.dot(out[-2] - sn["o"], v))
                te = find_end(sc, sn, t, -1 if t < t_in else 1, thr, maxgap)
                out[-1] = sn["o"] + v * te
    rep = {"segments": n, "unfitted": unfit, "rms": float(np.mean([s["rms"] for s in segs if s])) if any(segs) else None,
           "max_move_px": float(max(np.hypot(*(a - b)) for a, b in zip(out, G if len(G) == len(out) else out)))}
    return {"points": [tuple(map(float, p)) for p in out], "segs": segs, "report": rep}
