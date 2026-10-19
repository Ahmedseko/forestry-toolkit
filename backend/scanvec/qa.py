"""scanvec.qa - objective checks: stroke-centre offset, topology, coverage, uncovered ink."""
import math
import numpy as np
import shapely
from shapely.geometry import LineString, Point
from scipy import ndimage as ndi
from . import fit as F


def segment_offsets(sheet, a, b, halfw=6.0, thr=90.0, step=2.0):
    """signed offset (px) of the drawn stroke centre from segment a->b along it. Returns (median, p90 of |dev|, ink fraction, n)"""
    a = np.asarray(a, float)
    b = np.asarray(b, float)
    L = float(np.hypot(*(b - a)))
    if L < 8:
        return None
    u = (b - a) / L
    n = np.array([-u[1], u[0]])
    ts = np.arange(2.0, L - 2.0, step)
    offs = np.arange(-halfw, halfw + 1e-9, 0.5)
    pts = a + ts[:, None, None] * u + offs[None, :, None] * n
    prof = sheet.samp(pts.reshape(-1, 2)).reshape(len(ts), len(offs))
    cs = []
    for row in prof:
        rr = F.runs(row, thr)
        if not rr:
            continue
        r0, r1 = min(rr, key=lambda r: 0 if offs[r[0]] <= 0 <= offs[r[1]] else min(abs(offs[r[0]]), abs(offs[r[1]])))
        if offs[r1] - offs[r0] > 0.8 * 2 * halfw:
            continue
        w = row[r0:r1 + 1]
        cs.append(float((offs[r0:r1 + 1] * w).sum() / w.sum()))
    if len(cs) < 3:
        return {"median": None, "p90": None, "ink": len(cs) / max(1, len(ts)), "n": len(cs), "len": L}
    cs = np.array(cs)
    med = float(np.median(cs))
    return {"median": med, "p90": float(np.percentile(np.abs(cs - med), 90)), "ink": len(cs) / len(ts), "n": len(cs), "len": L}


def edge_offsets(model, sheet, min_len=12.0, thr=90.0):
    out = []
    for a, b, cid in model.segs:
        r = segment_offsets(sheet, model.V[a], model.V[b], thr=thr)
        if r is not None and r["len"] >= min_len:
            r["seg"] = (a, b)
            r["chain"] = cid
            out.append(r)
    return out


def topology_report(model, tol_px=6.0):
    """dangling ends and near-miss ends (free end within tol of another segment it does not touch)"""
    deg = {}
    for a, b, _ in model.segs:
        deg[a] = deg.get(a, 0) + 1
        deg[b] = deg.get(b, 0) + 1
    ends = [v for v, d in deg.items() if d == 1]
    lines = [LineString([model.V[a], model.V[b]]) for a, b, _ in model.segs]
    tree = shapely.STRtree(lines)
    near = []
    for v in ends:
        p = Point(model.V[v])
        best = None
        for j in tree.query(p.buffer(tol_px)):
            a, b, _ = model.segs[j]
            if v in (a, b):
                continue
            d = lines[j].distance(p)
            if best is None or d < best[0]:
                best = (d, j)
        if best is not None and best[0] > 0.05:
            near.append({"vertex": int(v), "xy": [float(model.V[v][0]), float(model.V[v][1])], "gap_px": float(best[0]), "to_chain": int(model.segs[best[1]][2])})
    return {"free_ends": len(ends), "near_miss": near}


def coverage_report(model, groups):
    """groups: {layer: [face id lists]} -> per layer overlaps/gaps using the shared vertex table"""
    res = {}
    for layer, glist in groups.items():
        polys = [model.group_polygon(g) for g in glist]
        r = {"features": len(polys)}
        try:
            r["valid_geometry"] = bool(all(shapely.is_valid(polys)))
            if hasattr(shapely, "coverage_is_valid") and len(polys) > 1:
                r["coverage_valid"] = bool(shapely.coverage_is_valid(np.array(polys, dtype=object)))
                if not r["coverage_valid"]:
                    bad = shapely.coverage_invalid_edges(np.array(polys, dtype=object))
                    r["invalid_edge_count"] = int(sum(0 if g is None or g.is_empty else 1 for g in bad))
            ov = 0.0
            for i in range(len(polys)):
                for j in range(i + 1, len(polys)):
                    ov += polys[i].intersection(polys[j]).area
            r["overlap_area_px2"] = round(ov, 3)
        except Exception as e:                       # report, never hide
            r["error"] = str(e)
        res[layer] = r
    return res


def uncovered_ink(sk, model, margin=3.5, min_len=90):
    """skeleton pixels farther than `margin` px from every model segment: connected pieces >= min_len. Returns list of bbox/len"""
    h, w = sk.shape
    mask = np.zeros(sk.shape, np.uint8)
    import cv2
    for a, b, _ in model.segs:
        cv2.line(mask, tuple(np.round(model.V[a]).astype(int)), tuple(np.round(model.V[b]).astype(int)), 1, 1)
    near = ndi.binary_dilation(mask > 0, iterations=int(math.ceil(margin)))
    left = sk & ~near
    lab, n = ndi.label(left, structure=np.ones((3, 3)))
    out = []
    if n == 0:
        return out
    sizes = ndi.sum(left, lab, range(1, n + 1))
    objs = ndi.find_objects(lab)
    for i, s in enumerate(sizes):
        if s >= min_len:
            sl = objs[i]
            out.append({"len_px": int(s), "bbox": [sl[1].start, sl[0].start, sl[1].stop, sl[0].stop]})
    out.sort(key=lambda r: -r["len_px"])
    return out
