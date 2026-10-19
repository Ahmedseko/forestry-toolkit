"""scanvec.dashes - find dashed / dash-dot lines among the short, line-like ink components and turn each run into ONE logical edge."""
import math
import numpy as np
from . import fit as F


def _dash_candidates(T, comps, min_len=10.0, max_len=260.0, min_elong=8.0):
    """short components that are straight strokes: centre, unit direction, length, end points (x,y)"""
    out = []
    for c in comps:
        if c["length"] < min_len or c["length"] > max_len:
            continue
        pts = np.vstack([T.chains[i]["pts"] for i in c["chains"]])
        if len(pts) < 4:
            continue
        o = pts.mean(0)
        _, sv, vt = np.linalg.svd(pts - o, full_matrices=False)
        if sv[1] > 1e-6 and sv[0] / sv[1] < min_elong:
            continue
        v = vt[0]
        t = (pts - o) @ v
        n = np.array([-v[1], v[0]])
        if np.abs((pts - o) @ n).max() > 4.0:             # not straight enough (letters, curves, corners)
            continue
        out.append({"o": o, "v": v, "t0": float(t.min()), "t1": float(t.max()), "len": float(t.max() - t.min()), "chains": c["chains"]})
    return out


def find_dashed_runs(T, comps, ang_tol=2.5, off_tol=3.0, gap_factor=3.0, min_members=3, min_span=90.0, gap_cv_max=0.8):
    """Group collinear dash candidates (angle within ang_tol deg, centre-line offset within off_tol px, consecutive gaps bounded).
    Returns list of runs: dict(members, p, q, gaps)"""
    D = _dash_candidates(T, comps)
    n = len(D)
    if n < min_members:
        return []
    ang = np.array([math.degrees(math.atan2(d["v"][1], d["v"][0])) % 180.0 for d in D])
    parent = list(range(n))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    order = np.argsort(ang)
    for ii in range(n):
        i = order[ii]
        for jj in range(ii + 1, n):
            j = order[jj]
            da = ang[j] - ang[i]
            if da > ang_tol and (180.0 - da) > ang_tol:
                if da > ang_tol:
                    break
            dd = min(da, 180.0 - da)
            if dd > ang_tol:
                continue
            a, b = D[i], D[j]
            nrm = np.array([-a["v"][1], a["v"][0]])
            off = abs(float((b["o"] - a["o"]) @ nrm))
            if off > off_tol:
                continue
            # along-axis gap between the two intervals
            tj0 = float((b["o"] + b["v"] * b["t0"] - a["o"]) @ a["v"])
            tj1 = float((b["o"] + b["v"] * b["t1"] - a["o"]) @ a["v"])
            lo, hi = min(tj0, tj1), max(tj0, tj1)
            gap = max(0.0, max(a["t0"], lo) - min(a["t1"], hi))
            gap = max(lo - a["t1"], a["t0"] - hi, 0.0)
            if gap <= max(40.0, gap_factor * max(a["len"], b["len"])):
                parent[find(i)] = find(j)
    groups = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    runs = []
    for g in groups.values():
        if len(g) < min_members:
            continue
        mem = [D[i] for i in g]
        P = np.vstack([np.array([m["o"] + m["v"] * m["t0"], m["o"] + m["v"] * m["t1"]]) for m in mem])
        o, v, rms = F.tls_line(P)
        t = (P - o) @ v
        span = float(t.max() - t.min())
        if span < min_span:
            continue
        order_t = np.argsort([((m["o"] - o) @ v) for m in mem])
        gaps = []
        for a, b in zip(order_t[:-1], order_t[1:]):
            ma, mb = mem[a], mem[b]
            ta1 = float((ma["o"] + ma["v"] * ma["t1"] - o) @ v)
            ta0 = float((ma["o"] + ma["v"] * ma["t0"] - o) @ v)
            tb0 = float((mb["o"] + mb["v"] * mb["t0"] - o) @ v)
            tb1 = float((mb["o"] + mb["v"] * mb["t1"] - o) @ v)
            gaps.append(max(min(tb0, tb1) - max(ta0, ta1), 0.0))
        if len(gaps) >= 2 and np.mean(gaps) > 1e-6 and (np.std(gaps) / np.mean(gaps)) > gap_cv_max and np.mean(gaps) > 3:
            continue
        runs.append({"members": len(mem), "p": o + v * t.min(), "q": o + v * t.max(), "gaps": [round(x, 1) for x in gaps], "rms": rms,
                     "chains": [c for m in mem for c in m["chains"]], "span": span})
    return runs


def run_to_chain(sheet, run, thr=60.0):
    """one straight chain for a dashed run, refitted on the grayscale (stations inside gaps are ignored)"""
    f = F.fit_piece(sheet, run["p"], run["q"], halfw=6.0, thr=thr, step=2.0, margin=0.0)
    if f is None:
        return np.array([run["p"], run["q"]])
    p = F.project_on(f, run["p"])
    q = F.project_on(f, run["q"])
    return np.array([p, q])
