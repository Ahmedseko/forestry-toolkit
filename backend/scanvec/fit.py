"""scanvec.fit - sub-pixel straight-line fits on the ORIGINAL grayscale, and shared-node solving."""
import math
import numpy as np
from scipy import ndimage as ndi
from skimage.measure import approximate_polygon


class Sheet:
    """grayscale + darkness helpers"""

    def __init__(self, gray):
        self.g = gray
        self.h, self.w = gray.shape
        self.d = 255.0 - gray.astype(np.float32)

    def samp(self, xy, order=1):
        xy = np.asarray(xy, float)
        return ndi.map_coordinates(self.d, [xy[:, 1] - 0.5, xy[:, 0] - 0.5], order=order, mode="nearest")


def runs(profile, thr):
    m = profile > thr
    if not m.any():
        return []
    d = np.diff(np.concatenate([[0], m.astype(int), [0]]))
    return list(zip(np.where(d == 1)[0], np.where(d == -1)[0] - 1))


def tls_line(P, w=None):
    """total least squares line through points: returns (centroid o, unit direction v, rms)"""
    P = np.asarray(P, float)
    w = np.ones(len(P)) if w is None else np.asarray(w, float)
    o = (P * w[:, None]).sum(0) / w.sum()
    X = (P - o) * np.sqrt(w)[:, None]
    _, _, vt = np.linalg.svd(X, full_matrices=False)
    v = vt[0]
    n = np.array([-v[1], v[0]])
    rms = float(np.sqrt(np.sum(w * ((P - o) @ n) ** 2) / w.sum()))
    return o, v, rms


def fit_piece(sheet, p, q, halfw=7.0, thr=90.0, step=2.0, margin=3.0):
    """Fit the drawn straight stroke between guide points p,q. Stations along p->q: darkness profile across the stroke,
    nearest dark run to the guide, intensity-weighted centre; robust TLS through the centres.
    Returns dict(o,v,rms,n,cover,width,t0,t1) in a frame where t is distance along v from o, or None."""
    p = np.asarray(p, float)
    q = np.asarray(q, float)
    L = float(np.hypot(*(q - p)))
    if L < 6:
        return None
    u = (q - p) / L
    nrm = np.array([-u[1], u[0]])
    ts = np.arange(min(margin, L / 4), L - min(margin, L / 4) + 1e-9, step)
    offs = np.arange(-halfw, halfw + 1e-9, 0.5)
    pts = p + ts[:, None, None] * u + offs[None, :, None] * nrm
    prof = sheet.samp(pts.reshape(-1, 2)).reshape(len(ts), len(offs))
    C, W, T, have = [], [], [], 0
    for i, row in enumerate(prof):
        rr = runs(row, thr)
        if not rr:
            continue
        a, b = min(rr, key=lambda r: 0 if offs[r[0]] <= 0 <= offs[r[1]] else min(abs(offs[r[0]]), abs(offs[r[1]])))
        if offs[b] - offs[a] > 2 * halfw * 0.8:
            continue                                   # run fills the whole window: not a stroke (blob / text)
        w = row[a:b + 1]
        c = float((offs[a:b + 1] * w).sum() / w.sum())
        C.append(c)
        W.append(offs[b] - offs[a] + 0.5)
        T.append(ts[i])
        have += 1
    if have < max(3, 0.25 * len(ts)):
        return None
    C = np.array(C)
    T = np.array(T)
    keep = np.ones(len(C), bool)
    for _ in range(5):
        if keep.sum() >= 3:
            b1, a1 = np.polyfit(T[keep], C[keep], 1)
        else:
            b1, a1 = 0.0, float(np.median(C))
        res = np.abs(C - (a1 + b1 * T))
        s = max(0.6, 2.2 * float(np.median(res[keep]))) if keep.any() else 0.6
        keep = res <= s
    if keep.sum() < 3:
        return None
    res = np.abs(C - (a1 + b1 * T))
    P = p + T[keep, None] * u + C[keep, None] * nrm
    o, v, rms = tls_line(P)
    if np.dot(v, u) < 0:
        v = -v
    return {"o": o, "v": v, "rms": rms, "n": int(keep.sum()), "cover": float(keep.sum() / len(ts)),
            "width": float(np.median(np.array(W)[keep])), "guide": (p, q)}


def pixel_fit(P):
    """fallback: TLS through skeleton pixels"""
    o, v, rms = tls_line(P)
    return {"o": o, "v": v, "rms": rms, "n": len(P), "cover": 1.0, "width": 0.0, "guide": (P[0], P[-1])}


def split_chain(pts, eps=1.4, min_piece=8.0):
    """Douglas-Peucker breakpoints on a pixel chain (x,y)"""
    if len(pts) < 3:
        return np.asarray(pts, float)
    ap = approximate_polygon(np.asarray(pts, float), tolerance=eps)
    # drop pieces shorter than min_piece by removing the interior vertex between them (keeps ends)
    out = [ap[0]]
    for i in range(1, len(ap) - 1):
        if np.hypot(*(ap[i] - out[-1])) >= min_piece:
            out.append(ap[i])
    out.append(ap[-1])
    return np.array(out)


def line_through(f):
    return f["o"], f["v"]


def intersect_lines(f1, f2, min_sin=0.12):
    o1, v1, o2, v2 = f1["o"], f1["v"], f2["o"], f2["v"]
    cr = v1[0] * v2[1] - v1[1] * v2[0]
    if abs(cr) < min_sin:
        return None
    t = ((o2[0] - o1[0]) * v2[1] - (o2[1] - o1[1]) * v2[0]) / cr
    return o1 + v1 * t


def project_on(f, pt):
    return f["o"] + f["v"] * float(np.dot(np.asarray(pt, float) - f["o"], f["v"]))


def solve_point(lines, init, weights=None, prior=0.02):
    """point minimising weighted squared distance to the given fitted lines (+ weak pull to init).
    Returns (point, cond) where cond is the conditioning of the 2x2 system (large = nearly parallel lines)."""
    A = np.zeros((2, 2))
    b = np.zeros(2)
    for i, f in enumerate(lines):
        n = np.array([-f["v"][1], f["v"][0]])
        w = 1.0 if weights is None else weights[i]
        A += w * np.outer(n, n)
        b += w * n * float(n @ f["o"])
    A += prior * np.eye(2)
    b += prior * np.asarray(init, float)
    try:
        x = np.linalg.solve(A, b)
    except np.linalg.LinAlgError:
        return np.asarray(init, float), 1e9
    ev = np.linalg.eigvalsh(A)
    return x, float(ev[1] / max(ev[0], 1e-12))


def extend_to_stroke_end(sheet, pt, direction, thr=90.0, max_ext=14.0):
    """move a free stroke end outward along its direction to where the ink really stops (skeleton ends fall short by ~half a width)"""
    pt = np.asarray(pt, float)
    d = np.asarray(direction, float)
    d = d / max(np.hypot(*d), 1e-9)
    ts = np.arange(0, max_ext + 1e-9, 0.5)
    val = sheet.samp(pt + ts[:, None] * d)
    below = np.where(val < thr)[0]
    if len(below) == 0:
        return pt + d * max_ext
    return pt + d * max(0.0, ts[below[0]] - 0.5)
