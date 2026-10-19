"""Line atlas: every long straight stroke on the native scan as a numbered, sub-pixel line object.

skeleton of the ink -> probabilistic Hough -> cluster collinear segments (so dashed lines become one)
-> refit every cluster on the actual skeleton pixels (robust) -> extents from the pixels.
"""
import sys, os, json, math, time, numpy as np, cv2
sp = r"C:\Users\AHMEDS~1\AppData\Local\Temp\claude\c--Users-ahmedseko-Documents-GitHub-arcgis\230945df-71ce-4466-948a-46143352069a\scratchpad"
sys.path.insert(0, sp)
import nv
from skimage.morphology import skeletonize, remove_small_objects
from scipy import ndimage as ndi

OUT = sp + r"\atlas.json"
SKEL = sp + r"\skel.npy"


def skeleton(sc, thr=150, cache=True, path=None):
    path = path or SKEL
    if cache and os.path.exists(path):
        return np.load(path)
    ink = remove_small_objects(sc.g < thr, 10)
    sk = skeletonize(ink)
    np.save(path, sk)
    return sk


def build(thr=150, min_len=45, gap_max=170, ang_tol=1.0, off_tol=3.0, hough_thr=40, hough_gap=14, out=None, skel=None):
    t0 = time.time()
    sc = nv.Scan()
    sk = skeleton(sc, thr, path=skel)
    ys, xs = np.nonzero(sk)
    P = np.c_[xs + 0.5, ys + 0.5]
    print("skeleton px: %d  (%.0fs)" % (len(P), time.time() - t0))
    img = (sk * 255).astype(np.uint8)
    H = cv2.HoughLinesP(img, 1, math.pi / 1440, hough_thr, minLineLength=min_len, maxLineGap=hough_gap)
    segs = H.reshape(-1, 4).astype(np.float64)
    segs[:, [0, 2]] += 0.5
    segs[:, [1, 3]] += 0.5
    print("hough segments: %d  (%.0fs)" % (len(segs), time.time() - t0))
    d = segs[:, 2:] - segs[:, :2]
    L = np.hypot(d[:, 0], d[:, 1])
    th = np.degrees(np.arctan2(d[:, 1], d[:, 0])) % 180.0
    order = np.argsort(th)
    segs, L, th = segs[order], L[order], th[order]
    u = np.c_[np.cos(np.radians(th)), np.sin(np.radians(th))]
    nrm = np.c_[-u[:, 1], u[:, 0]]
    mid = (segs[:, :2] + segs[:, 2:]) / 2
    n = len(segs)
    parent = np.arange(n)

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    th_ext = np.concatenate([th, th + 180.0])
    for i in range(n):
        lo = np.searchsorted(th_ext, th[i] - ang_tol, "left"); hi = np.searchsorted(th_ext, th[i] + ang_tol, "right")
        cand = np.arange(lo, hi) % n
        cand = np.unique(cand[cand != i])
        if not len(cand):
            continue
        off = np.abs((mid[cand] - mid[i]) @ nrm[i])
        e1 = np.abs((segs[cand, :2] - mid[i]) @ nrm[i]); e2 = np.abs((segs[cand, 2:] - mid[i]) @ nrm[i])
        ok = (np.maximum(e1, e2) <= off_tol * 1.8) & (off <= off_tol)
        cand = cand[ok]
        if not len(cand):
            continue
        ai = (segs[i, :2] - mid[i]) @ u[i]; bi = (segs[i, 2:] - mid[i]) @ u[i]
        lo_i, hi_i = min(ai, bi), max(ai, bi)
        pa = (segs[cand, :2] - mid[i]) @ u[i]; pb = (segs[cand, 2:] - mid[i]) @ u[i]
        gap = np.maximum(0, np.maximum(lo_i, np.minimum(pa, pb)) - np.minimum(hi_i, np.maximum(pa, pb)))
        for j in cand[gap <= gap_max]:
            ri, rj = find(i), find(j)
            if ri != rj:
                parent[rj] = ri
    roots = np.array([find(i) for i in range(n)])
    print("clusters: %d  (%.0fs)" % (len(np.unique(roots)), time.time() - t0))
    # skeleton pixels indexed on a grid for fast neighbourhood queries
    from scipy.spatial import cKDTree
    tree = cKDTree(P)
    lines = []
    for r in np.unique(roots):
        idx = np.where(roots == r)[0]
        pts = np.vstack([segs[idx, :2], segs[idx, 2:]])
        c = pts.mean(0)
        _, _, vt = np.linalg.svd(pts - c, full_matrices=False)
        v = vt[0]
        if v[0] < 0 or (v[0] == 0 and v[1] < 0):
            v = -v
        nv_ = np.array([-v[1], v[0]])
        tt = (pts - c) @ v
        a0, a1 = tt.min() - 6, tt.max() + 6
        cx = c + v * (a0 + a1) / 2
        rad = (a1 - a0) / 2 + 4
        cand = np.array(tree.query_ball_point(cx, rad))
        if len(cand) < 8:
            continue
        Q = P[cand]
        # iterative robust refit on skeleton pixels within +-2.5 px of the line
        o, vv = c.copy(), v.copy()
        for _ in range(4):
            nn = np.array([-vv[1], vv[0]])
            rel = Q - o
            off = rel @ nn; t = rel @ vv
            m = (np.abs(off) <= 2.5) & (t >= a0 - 2) & (t <= a1 + 2)
            if m.sum() < 8:
                break
            S = Q[m]
            o = S.mean(0)
            _, _, vt2 = np.linalg.svd(S - o, full_matrices=False)
            vv = vt2[0] if vt2[0][0] * v[0] + vt2[0][1] * v[1] > 0 else -vt2[0]
        else:
            nn = np.array([-vv[1], vv[0]])
            rel = Q - o
            off = rel @ nn; t = rel @ vv
            m = (np.abs(off) <= 1.8) & (t >= a0 - 2) & (t <= a1 + 2)
            if m.sum() < 8:
                continue
            tm = t[m]
            t0_, t1_ = float(tm.min()), float(tm.max())
            length = t1_ - t0_
            if length < min_len:
                continue
            # coverage: fraction of 1px bins along the line that hold skeleton pixels
            bins = np.unique(np.floor(tm - t0_).astype(int))
            cover = len(bins) / max(1.0, length)
            res = np.abs(off[m])
            lines.append({"p": (o + vv * t0_).tolist(), "q": (o + vv * t1_).tolist(), "len": length, "cover": float(min(1, cover)),
                          "ang": float(math.degrees(math.atan2(vv[1], vv[0])) % 180.0), "rms": float(np.sqrt((res ** 2).mean())), "nseg": int(len(idx))})
    lines.sort(key=lambda l: -l["len"])
    for i, l in enumerate(lines):
        l["id"] = i + 1
    json.dump(lines, open(out or OUT, "w"))
    print("atlas: %d lines >= %d px  (%.0fs)" % (len(lines), min_len, time.time() - t0))
    return lines


def view(sc, lines, crop, zoom, path, min_len=0, only=None, label_min=60, extra=None):
    x0, y0, x1, y1 = [int(v) for v in crop]
    img = cv2.cvtColor(sc.g[y0:y1, x0:x1], cv2.COLOR_GRAY2BGR)
    img = cv2.resize(img, None, fx=zoom, fy=zoom, interpolation=cv2.INTER_CUBIC)
    for l in lines:
        if l["len"] < min_len or (only is not None and l["id"] not in only):
            continue
        p = (np.array(l["p"]) - [x0, y0]) * zoom; q = (np.array(l["q"]) - [x0, y0]) * zoom
        if max(p[0], q[0]) < 0 or min(p[0], q[0]) > img.shape[1] or max(p[1], q[1]) < 0 or min(p[1], q[1]) > img.shape[0]:
            continue
        pal = [(0, 0, 230), (200, 0, 0), (0, 150, 0), (200, 0, 200), (0, 140, 255), (160, 160, 0)]
        col = pal[l["id"] % len(pal)]
        cv2.line(img, tuple(np.round(p).astype(int)), tuple(np.round(q).astype(int)), col, 2, cv2.LINE_AA)
        if l["len"] >= label_min:
            m = ((p + q) / 2).astype(int)
            cv2.putText(img, str(l["id"]), (m[0] + 4, m[1] - 4), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 4, cv2.LINE_AA)
            cv2.putText(img, str(l["id"]), (m[0] + 4, m[1] - 4), cv2.FONT_HERSHEY_SIMPLEX, 0.6, col, 1, cv2.LINE_AA)
    cv2.imwrite(path, img)


if __name__ == "__main__":
    build()
