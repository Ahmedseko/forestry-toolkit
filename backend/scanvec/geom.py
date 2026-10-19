"""scanvec.geom - turn the pruned pixel graph into straight, shared-vertex geometry and faces."""
import math
import numpy as np
import shapely
from shapely.geometry import LineString, Polygon
from . import fit as F


def fit_chain(sheet, c, eps=1.4, thr=90.0):
    """piecewise straight fit of one chain -> list of pieces {p, q, f}"""
    pts = c["pts"]
    if len(pts) < 3:
        return []
    br = F.split_chain(pts, eps=eps)
    pieces = []
    for k in range(len(br) - 1):
        p, q = br[k], br[k + 1]
        f = F.fit_piece(sheet, p, q, halfw=7.0, thr=thr)
        if f is None:
            seg = _pixels_between(pts, p, q)
            f = F.pixel_fit(seg) if len(seg) >= 3 else None
        pieces.append({"p": p, "q": q, "f": f})
    return pieces


def _pixels_between(pts, p, q):
    i = int(np.argmin(np.hypot(*(pts - p).T)))
    j = int(np.argmin(np.hypot(*(pts - q).T)))
    if i > j:
        i, j = j, i
    return pts[i:j + 1]


def build_geometry(sheet, T, comp_min_len=250.0, thr=90.0, progress=None):
    """Fits every chain of every big-enough component, then solves node positions from the incident fitted lines.
    Returns dict(chains: id -> vertex array, nodes: id -> xy, node_cond, fitted, comps)"""
    comps = [c for c in T.components() if c["length"] >= comp_min_len]
    keep = set()
    for c in comps:
        keep.update(c["chains"])
    fitted = {}
    n_done = 0
    for cid in keep:
        fitted[cid] = fit_chain(sheet, T.chains[cid], thr=thr)
        n_done += 1
        if progress and n_done % 200 == 0:
            progress(n_done, len(keep))
    node_pos = {}
    node_cond = {}
    for n in list(T.nodes):
        inc = [cid for cid in T.adj.get(n, []) if cid in keep]
        if not inc:
            continue
        lines = []
        for cid in inc:
            c = T.chains[cid]
            pcs = fitted[cid]
            if not pcs:
                continue
            piece = pcs[0] if c["a"] == n else pcs[-1]
            if piece["f"] is not None:
                lines.append(piece["f"])
        init = np.array(T.nodes[n]["xy"], float)
        if len(inc) == 1:
            if lines:
                x = F.project_on(lines[0], init)
                outward = T.end_direction(inc[0], n)
                x = F.extend_to_stroke_end(sheet, x, outward, thr=thr)
                node_pos[n] = x
            else:
                node_pos[n] = init
            node_cond[n] = 1.0
        elif len(lines) >= 2:
            x, cond = F.solve_point(lines, init)
            if np.hypot(*(x - init)) > 12.0:
                x = init
            node_pos[n] = x
            node_cond[n] = cond
        else:
            node_pos[n] = init
            node_cond[n] = 1.0
    out = {}
    for cid in keep:
        c = T.chains[cid]
        pcs = fitted[cid]
        a, b = c["a"], c["b"]
        verts = [node_pos.get(a, np.array(T.nodes[a]["xy"], float))]
        for k in range(len(pcs) - 1):
            f1, f2 = pcs[k]["f"], pcs[k + 1]["f"]
            x = None
            if f1 is not None and f2 is not None:
                x = F.intersect_lines(f1, f2)
                if x is not None and np.hypot(*(x - pcs[k]["q"])) > 8.0:
                    x = None
            if x is None:
                x = pcs[k]["q"].copy()
            verts.append(x)
        verts.append(node_pos.get(b, np.array(T.nodes[b]["xy"], float)))
        out[cid] = np.array(verts)
    return {"chains": out, "nodes": node_pos, "node_cond": node_cond, "fitted": fitted, "comps": comps}


def faces_from_chains(chains, min_area=20.0):
    """node + polygonize_full on the shared-vertex linework. Returns faces, dangles, cuts, noded linework"""
    lines = []
    for cid, v in chains.items():
        v = np.asarray(v, float)
        keep = [0] + [i for i in range(1, len(v)) if np.hypot(*(v[i] - v[i - 1])) > 1e-6]
        v = v[keep]
        if len(v) >= 2:
            lines.append(LineString(v))
    ml = shapely.MultiLineString(lines)
    noded = shapely.node(ml)
    polys, cuts, dangles, invalid = shapely.polygonize_full(shapely.get_parts(noded))
    faces = [p for p in shapely.get_parts(polys) if p.area >= min_area]
    return faces, list(shapely.get_parts(dangles)), list(shapely.get_parts(cuts)), noded
