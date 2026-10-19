"""scanvec.selftest - synthetic survey-like drawing with KNOWN geometry -> run the pipeline -> measure real error.

    python -m scanvec.selftest [--seed N] [--out DIR]

The drawing contains: an L-shaped house (thick wall, slanted hatch ticks), a porch and a stoop sharing house walls, a
staircase (treads), a dashed boundary, a sidewalk (double line), text, a small rotation + anisotropic scale + blur + noise.
Truth polygons are warped with the SAME matrix, so errors are measured in native pixels. Rendering is 4x supersampled and
area-averaged (sub-pixel phase), independent of the algorithm."""
import argparse
import json
import math
import os
import sys
import tempfile
import time

import cv2
import numpy as np
from shapely.geometry import Polygon
from shapely.ops import unary_union

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from scanvec import session as S, ops, regularize  # noqa: E402

SS = 4   # supersampling


def build_truth(rng):
    """polygons in a 'design' frame (px at final scale)"""
    house = [(300, 300), (900, 300), (900, 560), (1180, 560), (1180, 900), (300, 900)]          # L shape
    porch = [(300, 620), (300, 840), (230, 840), (230, 620)]                                      # shares x=300 wall (partly)
    stoop = [(520, 300), (520, 230), (700, 230), (700, 300)]                                      # shares y=300 wall
    steps = [(1180, 640), (1250, 640), (1250, 820), (1180, 820)]                                  # treads across x
    sidewalk_in = (110, 150)
    return {"house": house, "porch": porch, "stoop": stoop, "steps": steps}


def render(truth, rng, M, size=(2000, 1500), noise=6.0, blur=1.0):
    W, H = size
    img = np.full((H * SS, W * SS), 245, np.uint8)
    # paper gradient
    gx = np.linspace(0, 6, W * SS, dtype=np.float32)[None, :]
    img = np.clip(img.astype(np.float32) - gx, 0, 255).astype(np.uint8)

    def poly(pts, th, close=True):
        p = (np.array(pts, float) * SS).round().astype(np.int32)
        cv2.polylines(img, [p], close, 0, int(round(th * SS)), cv2.LINE_AA)

    # warp = pre-applied by drawing in warped coordinates
    def w(pts):
        a = np.c_[np.array(pts, float), np.ones(len(pts))] @ M.T
        return a
    poly(w(truth["house"]), 8)
    poly(w(truth["porch"]), 4)
    poly(w(truth["stoop"]), 4)
    poly(w(truth["steps"]), 4)
    # treads of the steps
    for y in (680, 720, 760, 800):
        poly(w([(1180, y), (1250, y)]), 3, close=False)
    # hatch ticks inside the house walls (slanted ~30 deg from the wall)
    ticks = []
    for x in range(330, 880, 55):
        ticks.append(((x, 300), (x + 22, 328)))
    for y in range(600, 880, 55):
        ticks.append(((1180, y), (1152, y + 18)))
    for a, b in ticks:
        poly(w([a, b]), 3, close=False)
    # dashed boundary (rectangle far from the house), dash 46 gap 22, width 5
    bnd = [(120, 150), (1500, 150), (1500, 1250), (120, 1250)]
    for a, b in zip(bnd, bnd[1:] + bnd[:1]):
        a = np.array(a, float); b = np.array(b, float); L = np.hypot(*(b - a)); u = (b - a) / L
        t = 0.0
        while t < L:
            t1 = min(L, t + 46)
            poly(w([a + u * t, a + u * t1]), 5, close=False)
            t += 68
    # sidewalk: two parallel thin lines
    poly(w([(100, 1100), (1450, 1100)]), 3, close=False)
    poly(w([(100, 1160), (1450, 1160)]), 3, close=False)
    # text
    for txt, pos in (("HOUSE", (520, 640)), ("2.18 ACRES", (380, 1030)), ("S 88-16-11 E  236.82", (700, 120))):
        p = w([pos])[0]
        cv2.putText(img, txt, (int(p[0] * SS), int(p[1] * SS)), cv2.FONT_HERSHEY_SIMPLEX, 1.1 * SS, 0, int(2 * SS), cv2.LINE_AA)
    img = cv2.resize(img, (W, H), interpolation=cv2.INTER_AREA).astype(np.float32)
    img = cv2.GaussianBlur(img, (0, 0), blur)
    img += rng.normal(0, noise, img.shape).astype(np.float32)
    return np.clip(img, 0, 255).astype(np.uint8)


def make_M(rot_deg=0.4, sx=1.002, sy=0.999, tx=37.3, ty=21.6):
    c, s = math.cos(math.radians(rot_deg)), math.sin(math.radians(rot_deg))
    return np.array([[sx * c, -s, tx], [sy * s, sy * c * 1.0, ty]], float)


def poly_err(truth_poly, result_poly):
    """max / mean distance between boundaries (sampled), in px"""
    from shapely.geometry import LineString
    a, b = truth_poly.exterior, result_poly.exterior
    sa = [a.interpolate(d) for d in np.arange(0, a.length, 2.0)]
    sb = [b.interpolate(d) for d in np.arange(0, b.length, 2.0)]
    d1 = [b.distance(p) for p in sa]
    d2 = [a.distance(p) for p in sb]
    d = np.array(d1 + d2)
    return float(d.mean()), float(np.percentile(d, 95)), float(d.max())


def run(seed=1, out=None, keep=False):
    rng = np.random.default_rng(seed)
    truth = build_truth(rng)
    M = make_M()
    img = render(truth, rng, M)
    out = out or tempfile.mkdtemp(prefix="scanvec_selftest_")
    os.makedirs(out, exist_ok=True)
    png = os.path.join(out, "synthetic.png")
    cv2.imwrite(png, img)
    t0 = time.time()
    st = S.prepare(png, 1, comp_min_len=150.0)
    m = st.model
    res = {"seed": seed, "image": png, "seconds": round(time.time() - t0, 1), "faces": len(m.faces), "dangles": len(m.dangles)}

    def wp(pts):
        a = np.c_[np.array(pts, float), np.ones(len(pts))] @ M.T
        return Polygon(a)
    TP = {k: wp(v) for k, v in truth.items()}
    # semantic step (what the assistant does): label faces by overlap with the truth region of each class
    items = []
    claimed = {}
    for name, P in TP.items():
        inside = [i for i in m.faces if m.polygon(i).area > 15 and m.polygon(i).intersection(P).area > 0.6 * m.polygon(i).area]
        claimed[name] = inside
        items.append({"layer": name, "faces": inside, "attributes": {}})
    # the house face must not also claim the porch/stoop/steps faces: remove ids claimed by smaller objects from the house
    for name in ("porch", "stoop", "steps"):
        claimed["house"] = [i for i in claimed["house"] if i not in claimed[name]]
    items[0]["faces"] = claimed["house"]
    ops.assign(st, items)
    allf = [i for v in claimed.values() for i in v]
    res["regularize"] = regularize.regularize_faces(m, allf, tol_deg=4.5, max_move=4.0)
    qa = ops.run_qa(st)
    res["qa_ok"] = qa["ok"]
    res["qa_offset_px"] = qa.get("offset_px")
    res["qa_layers"] = qa["layers"]
    errs = {}
    for name, P in TP.items():
        ids = [i for i in m.faces if i in claimed[name]]
        if not ids:
            errs[name] = {"error": "no face recovered"}
            continue
        U = m.group_polygon(ids)
        if U.geom_type != "Polygon":
            U = max(U.geoms, key=lambda g: g.area)
        iou = U.intersection(P).area / U.union(P).area
        mean, p95, mx = poly_err(P, U)
        errs[name] = {"iou": round(iou, 4), "boundary_mean_px": round(mean, 3), "boundary_p95_px": round(p95, 3), "boundary_max_px": round(mx, 3),
                      "faces_merged": len(ids)}
    res["accuracy"] = errs
    # gaps/overlaps among the house cluster
    U = unary_union([m.group_polygon(v) for v in claimed.values() if v])
    T = unary_union(list(TP.values()))
    res["union_symmetric_difference_px2"] = round(U.symmetric_difference(T).area, 1)
    res["overlap_between_classes_px2"] = round(sum(m.group_polygon(a).intersection(m.group_polygon(b)).area
                                                   for a in claimed.values() for b in claimed.values() if a is not b and a and b and a != b) / 2, 3)
    return res


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--out")
    a = ap.parse_args()
    print(json.dumps(run(a.seed, a.out), indent=1, default=float))
