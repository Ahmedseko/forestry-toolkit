"""Native-resolution (300 dpi) scan analysis helpers: ink mask, ridge line fitting, extents."""
import os, sys, math, json
import numpy as np
sys.path.insert(0, os.path.join(os.environ["LOCALAPPDATA"], "LandTreeAnalyzer", "pylibs"))
from scipy import ndimage as ndi

PDF = os.environ.get("SCAN_VEC_PDF", r"C:\path\to\your_scan.pdf")   # job-specific: set SCAN_VEC_PDF
NATIVE = os.path.join(os.environ["LOCALAPPDATA"], "LandTreeAnalyzer", "pdf", "native300.npy")
S = 3.0   # native px per 100-dpi px


def load_gray():
    if os.path.exists(NATIVE):
        return np.load(NATIVE)
    import pypdfium2 as p
    pg = p.PdfDocument(PDF)[0]
    for o in pg.get_objects():
        bm = o.get_bitmap()
        g = np.asarray(bm.to_pil().convert("L"), dtype=np.uint8)
        np.save(NATIVE, g)
        return g


class Scan:
    def __init__(self):
        self.g = load_gray()                       # uint8, 0 = black
        self.h, self.w = self.g.shape
        self.d = 255.0 - self.g.astype(np.float32)  # darkness
        self.ink = self.g < 140

    def samp(self, xy, order=1):
        """darkness at continuous coords (x,y), pixel centre at +0.5"""
        return ndi.map_coordinates(self.d, [xy[:, 1] - 0.5, xy[:, 0] - 0.5], order=order, mode="nearest")


def runs(profile, thr):
    """index ranges [a,b] (inclusive) where profile > thr"""
    m = profile > thr
    if not m.any():
        return []
    d = np.diff(np.concatenate([[0], m.astype(int), [0]]))
    a = np.where(d == 1)[0]; b = np.where(d == -1)[0] - 1
    return list(zip(a, b))


def fit_segment(sc, p, q, halfw=14, step=3.0, thr=90.0, margin=0.0, minfrac=0.25, offs_step=0.5):
    """Fit the drawn line closest to rough segment p->q (native px). Returns dict or None.

    For each station along p->q, take the dark run (darkness > thr) in the perpendicular profile
    nearest the rough line; its darkness-weighted centre is the stroke centre. A robust straight-line
    fit through those centres gives origin/direction; `cover` is the fraction of stations that had ink.
    """
    p = np.asarray(p, float); q = np.asarray(q, float)
    L = float(np.hypot(*(q - p)))
    if L < 8:
        return None
    u = (q - p) / L; n = np.array([-u[1], u[0]])
    ts = np.arange(margin, L - margin + 1e-9, step)
    offs = np.arange(-halfw, halfw + 1e-9, offs_step)
    pts = p + ts[:, None, None] * u + offs[None, :, None] * n
    prof = sc.samp(pts.reshape(-1, 2)).reshape(len(ts), len(offs))
    X, Y, W = [], [], []
    have = np.zeros(len(ts), bool)
    for i, row in enumerate(prof):
        rr = runs(row, thr)
        if not rr:
            continue
        # run nearest to the rough line (offset 0)
        a, b = min(rr, key=lambda r: 0 if offs[r[0]] <= 0 <= offs[r[1]] else min(abs(offs[r[0]]), abs(offs[r[1]])))
        w = row[a:b + 1]
        c = float((offs[a:b + 1] * w).sum() / w.sum())
        X.append(ts[i]); Y.append(c); W.append(offs[b] - offs[a] + offs_step)
        have[i] = True
    if len(X) < max(4, minfrac * len(ts)):
        return None
    X, Y, W = np.array(X), np.array(Y), np.array(W)
    keep = np.ones(len(X), bool)
    a_, b_ = float(np.median(Y)), 0.0
    for _ in range(6):
        if keep.sum() >= 3:
            b_, a_ = np.polyfit(X[keep], Y[keep], 1)
        r = np.abs(Y - (a_ + b_ * X))
        s = max(0.6, 2.2 * float(np.median(r[keep])) if keep.any() else 0.6)
        keep = r <= s
    r = np.abs(Y - (a_ + b_ * X))
    o = p + n * a_
    v = u + n * b_
    v = v / np.hypot(*v)
    return {"o": o, "v": v, "rms": float(np.sqrt(np.mean(r[keep] ** 2))), "cover": float(have.mean()),
            "n": int(keep.sum()), "width": float(np.median(W[keep])), "t0": 0.0, "L": L, "p": p, "q": q}


def intersect(l1, l2):
    o1, v1, o2, v2 = l1["o"], l1["v"], l2["o"], l2["v"]
    cr = v1[0] * v2[1] - v1[1] * v2[0]
    if abs(cr) < 1e-6:
        return None
    t = ((o2[0] - o1[0]) * v2[1] - (o2[1] - o1[1]) * v2[0]) / cr
    return o1 + v1 * t
