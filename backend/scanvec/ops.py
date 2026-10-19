"""scanvec.ops - the operations behind the scan_* MCP tools. All take/return plain JSON-able data."""
import hashlib
import math
import os
import numpy as np
import cv2
import shapely
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union, linemerge

from . import qa, regularize, cogo, fit as F
from .session import rebuild


# ------------------------------------------------------------------ helpers
def layer_color(name):
    h = int(hashlib.md5(name.encode()).hexdigest()[:6], 16)
    return (60 + (h & 0xFF) % 160, 60 + ((h >> 8) & 0xFF) % 160, 60 + ((h >> 16) & 0xFF) % 160)


def affine(st):
    return st.calib["affine"] if st.calib else None


def to_ground(st, xy):
    a = affine(st)
    xy = np.asarray(xy, float)
    if a is None:
        raise ValueError("sheet is not calibrated - run scan_calibrate first")
    X = a[0] * xy[..., 0] + a[1] * xy[..., 1] + a[2]
    Y = a[3] * xy[..., 0] + a[4] * xy[..., 1] + a[5]
    return np.stack([X, Y], axis=-1)


def ground_per_px(st):
    """ground units per native pixel (geometric mean of the two axes)"""
    a = affine(st)
    if a is None:
        return None
    return math.sqrt(abs(a[0] * a[4] - a[1] * a[3]))


# ------------------------------------------------------------------ view
def view(st, crop=None, show=("faces",), zoom=None, max_side=1600, face_ids=None, chain_ids=None, min_label_area=120.0,
         highlight=None, out_name="view.png"):
    g = np.asarray(st.gray)
    H, W = g.shape
    x0, y0, x1, y1 = [int(v) for v in (crop or [0, 0, W, H])]
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(W, x1), min(H, y1)
    if zoom is None:
        zoom = min(8.0, max_side / max(x1 - x0, y1 - y0))
    img = cv2.cvtColor(np.ascontiguousarray(g[y0:y1, x0:x1]), cv2.COLOR_GRAY2BGR)
    img = cv2.resize(img, None, fx=zoom, fy=zoom, interpolation=cv2.INTER_CUBIC if zoom > 1 else cv2.INTER_AREA)
    m = st.model
    show = set(show)

    def P(p):
        return (int(round((p[0] - x0) * zoom)), int(round((p[1] - y0) * zoom)))
    over = img.copy()
    labels_to_draw = []
    if "faces" in show or "labels" in show:
        for fid, f in m.faces.items():
            ring = m.V[f["ring"]]
            if (ring[:, 0].max() < x0 or ring[:, 0].min() > x1 or ring[:, 1].max() < y0 or ring[:, 1].min() > y1):
                continue
            if face_ids is not None and fid not in face_ids:
                continue
            lab = m.labels.get(fid)
            col = layer_color(lab["layer"]) if lab else (200, 200, 200)
            pts = np.array([P(p) for p in ring], np.int32)
            if lab or "faces" in show:
                cv2.fillPoly(over, [pts], col)
            cv2.polylines(img, [pts], True, (0, 0, 220) if not lab else tuple(int(c * 0.6) for c in col), 1, cv2.LINE_AA)
            if f["area"] >= min_label_area / (zoom if zoom < 1 else 1.0):
                poly = m.polygon(fid)
                rp = poly.representative_point()
                labels_to_draw.append((str(fid) + (":" + lab["layer"][:8] if lab else ""), P((rp.x, rp.y)), (0, 0, 0)))
    if highlight:
        for fid in highlight:
            if fid in m.faces:
                pts = np.array([P(p) for p in m.V[m.faces[fid]["ring"]]], np.int32)
                cv2.polylines(img, [pts], True, (0, 140, 255), 3, cv2.LINE_AA)
    img = cv2.addWeighted(over, 0.28, img, 0.72, 0)
    if "edges" in show:
        for a, b, cid in m.segs:
            pa, pb = m.V[a], m.V[b]
            if max(pa[0], pb[0]) < x0 or min(pa[0], pb[0]) > x1 or max(pa[1], pb[1]) < y0 or min(pa[1], pb[1]) > y1:
                continue
            if chain_ids is not None and cid not in chain_ids:
                continue
            lab = st.model.edge_labels.get(cid)
            col = layer_color(lab["layer"]) if lab else (180, 0, 0)
            cv2.line(img, P(pa), P(pb), col, 2 if lab else 1, cv2.LINE_AA)
        seen = set()
        for a, b, cid in m.segs:
            if cid in seen:
                continue
            pa, pb = m.V[a], m.V[b]
            c = ((pa[0] + pb[0]) / 2, (pa[1] + pb[1]) / 2)
            if x0 <= c[0] <= x1 and y0 <= c[1] <= y1 and np.hypot(*(pb - pa)) * zoom > 40:
                seen.add(cid)
                labels_to_draw.append(("e%d" % cid, P(c), (150, 0, 0)))
    if "nodes" in show:
        deg = {}
        for a, b, _ in m.segs:
            deg[a] = deg.get(a, 0) + 1
            deg[b] = deg.get(b, 0) + 1
        for v, d in deg.items():
            p = m.V[v]
            if not (x0 <= p[0] <= x1 and y0 <= p[1] <= y1):
                continue
            col = (0, 160, 0) if d >= 3 else (0, 0, 255) if d == 1 else None
            if col is None:
                continue
            cv2.circle(img, P(p), 3, col, -1, cv2.LINE_AA)
            labels_to_draw.append(("v%d" % v, (P(p)[0] + 4, P(p)[1] - 4), col))
    if "dangles" in show:
        for dg in m.dangles:
            cv2.polylines(img, [np.array([P(p) for p in dg], np.int32)], False, (0, 0, 255), 2, cv2.LINE_AA)
    for text, pos, col in labels_to_draw:
        cv2.putText(img, text, pos, cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 3, cv2.LINE_AA)
        cv2.putText(img, text, pos, cv2.FONT_HERSHEY_SIMPLEX, 0.5, col, 1, cv2.LINE_AA)
    path = os.path.join(st.dir, out_name)
    cv2.imwrite(path, img)
    return {"png": path, "crop": [x0, y0, x1, y1], "zoom": round(zoom, 3), "size": [img.shape[1], img.shape[0]]}


# ------------------------------------------------------------------ list
def list_items(st, kind="faces", bbox=None, min_area=0.0, limit=150):
    m = st.model
    s = ground_per_px(st)
    rows = []
    if kind == "faces":
        nb = m.neighbors()
        for fid, f in m.faces.items():
            c = m.centroid(fid)
            if bbox and not (bbox[0] <= c[0] <= bbox[2] and bbox[1] <= c[1] <= bbox[3]):
                continue
            if f["area"] < min_area:
                continue
            r = {"id": fid, "area_px2": round(f["area"], 1), "centroid": [round(c[0], 1), round(c[1], 1)],
                 "vertices": len(f["ring"]), "neighbors": sorted(nb[fid])[:12]}
            if s:
                r["area_units2"] = round(f["area"] * s * s, 2)
            if fid in m.labels:
                r["label"] = m.labels[fid]["layer"]
            rows.append(r)
        rows.sort(key=lambda r: -r["area_px2"])
    elif kind == "edges":
        by = m.chain_lines()
        for cid, segs in by.items():
            pts = np.array([p for s_ in segs for p in s_[:2]])
            c = pts.mean(0)
            if bbox and not (bbox[0] <= c[0] <= bbox[2] and bbox[1] <= c[1] <= bbox[3]):
                continue
            L = sum(float(np.hypot(*(b - a))) for a, b in [(s_[0], s_[1]) for s_ in segs])
            r = {"id": cid, "length_px": round(L, 1), "centre": [round(c[0], 1), round(c[1], 1)], "segments": len(segs)}
            if s:
                r["length_units"] = round(L * s, 2)
            if cid in m.edge_labels:
                r["label"] = m.edge_labels[cid]["layer"]
            rows.append(r)
        rows.sort(key=lambda r: -r["length_px"])
    return {"count": len(rows), "items": rows[:limit]}


# ------------------------------------------------------------------ assign / edit
def assign(st, items):
    m = st.model
    done = {"faces": 0, "edges": 0, "points": 0, "errors": []}
    for gi, it in enumerate(items):
        layer = it.get("layer")
        if not layer:
            done["errors"].append("item %d has no layer" % gi)
            continue
        attrs = it.get("attributes", {})
        grp = it.get("group") or "%s#%d" % (layer, len(m.labels) + len(m.edge_labels) + gi)
        for fid in it.get("faces", []):
            if fid not in m.faces:
                done["errors"].append("face %s does not exist" % fid)
                continue
            m.labels[fid] = {"layer": layer, "attrs": attrs, "group": grp, "geometry": "polygon", "dissolve": bool(it.get("dissolve", True))}
            done["faces"] += 1
        for cid in it.get("edges", []):
            if cid not in st.chains:
                done["errors"].append("edge %s does not exist" % cid)
                continue
            m.edge_labels[cid] = {"layer": layer, "attrs": attrs, "group": grp, "join": bool(it.get("join", True))}
            done["edges"] += 1
        for pt in it.get("points", []):
            st.points.append({"layer": layer, "xy": [float(pt[0]), float(pt[1])], "attrs": attrs, "snap": bool(it.get("snap_symbol", False))})
            done["points"] += 1
    return done


def unassign(st, faces=(), edges=(), layer=None):
    m = st.model
    n = 0
    for fid in list(m.labels):
        if (faces and fid in faces) or (layer and m.labels[fid]["layer"] == layer):
            del m.labels[fid]
            n += 1
    for cid in list(m.edge_labels):
        if (edges and cid in edges) or (layer and m.edge_labels[cid]["layer"] == layer):
            del m.edge_labels[cid]
            n += 1
    return {"removed": n}


def _free_ends(m):
    deg = {}
    for a, b, c in m.segs:
        if c in m.overlay:          # dashed / faint overlay lines never make a solid end "connected"
            continue
        deg.setdefault(a, []).append((b, c))
        deg.setdefault(b, []).append((a, c))
    return {v: nb[0] for v, nb in deg.items() if len(nb) == 1}


def bridges(st, mode="suggest", max_gap=24.0, max_angle=12.0, min_ink=0.0, only_chains=None):
    """close breaks: a free end continues straight to (a) another free end (collinear gap) or (b) a segment it points at (T/L)."""
    m = st.model
    sheet = st.get_sheet()
    ends = _free_ends(m)
    cand = []
    lines = [LineString([m.V[a], m.V[b]]) for a, b, _ in m.segs]
    tree = shapely.STRtree(lines)
    ends_xy = {v: m.V[v] for v in ends}
    for v, (nbv, cid) in ends.items():
        if only_chains and cid not in only_chains:
            continue
        p = m.V[v]
        d = p - m.V[nbv]
        L = np.hypot(*d)
        if L < 1e-6:
            continue
        d = d / L
        best = None
        # (a) another free end ahead, roughly collinear
        for u, (nbu, cu) in ends.items():
            if u == v or cu == cid:
                continue
            q = ends_xy[u]
            g = q - p
            gl = float(np.hypot(*g))
            if gl < 0.5 or gl > max_gap:
                continue
            ang = math.degrees(math.acos(max(-1.0, min(1.0, float(d @ g) / gl))))
            du = (q - m.V[nbu])
            du = du / max(np.hypot(*du), 1e-9)
            ang2 = math.degrees(math.acos(max(-1.0, min(1.0, float(-du @ g) / gl))))
            perp = abs(float(g[0] * d[1] - g[1] * d[0]))
            if ang <= max_angle and ang2 <= max_angle and perp <= max(3.0, 0.08 * gl):
                if best is None or gl < best["gap"]:
                    best = {"kind": "collinear", "from": int(v), "to_vertex": int(u), "gap": gl, "xy": [float(q[0]), float(q[1])]}
        # (b) ray hits a segment ahead
        if best is None:
            ray = LineString([p, p + d * max_gap])
            for j in tree.query(ray):
                a, b, cj = m.segs[j]
                if cj == cid or v in (a, b):
                    continue
                inter = ray.intersection(lines[j])
                if inter.is_empty or inter.geom_type != "Point":
                    continue
                t = float(np.hypot(inter.x - p[0], inter.y - p[1]))
                sd = (m.V[b] - m.V[a])
                sd = sd / max(np.hypot(*sd), 1e-9)
                sinang = abs(float(d[0] * sd[1] - d[1] * sd[0]))
                if sinang < 0.3 or t < 0.3:
                    continue
                if best is None or t < best["gap"]:
                    best = {"kind": "ray", "from": int(v), "to_chain": int(cj), "gap": t, "xy": [float(inter.x), float(inter.y)]}
        # (c) L-corner: this end and another free end both run into the point where their lines cross
        if best is None:
            for u, (nbu, cu) in ends.items():
                if u == v or cu == cid:
                    continue
                q = ends_xy[u]
                du = q - m.V[nbu]
                lu = float(np.hypot(*du))
                if lu < 1e-6:
                    continue
                du = du / lu
                cr = d[0] * du[1] - d[1] * du[0]
                if abs(cr) < 0.5:                      # need >= 30 deg
                    continue
                t1 = ((q[0] - p[0]) * du[1] - (q[1] - p[1]) * du[0]) / cr
                t2 = ((q[0] - p[0]) * d[1] - (q[1] - p[1]) * d[0]) / cr
                if -3.0 <= t1 <= max_gap and -3.0 <= t2 <= max_gap:
                    cost = abs(t1) + abs(t2)
                    if best is None or cost < best["gap"]:
                        X = p + d * t1
                        best = {"kind": "corner", "from": int(v), "to_vertex": int(u), "gap": cost, "xy": [float(X[0]), float(X[1])]}
        if best is not None:
            seg = np.linspace(p, best["xy"], max(2, int(best["gap"] / 2)))
            ink = float((sheet.samp(seg) > 60).mean()) if len(seg) > 1 else 1.0
            best["ink_fraction"] = round(ink, 2)
            best["chain"] = int(cid)
            if ink >= min_ink:
                cand.append(best)
    cand.sort(key=lambda c: c["gap"])
    res = {"candidates": len(cand), "items": [dict(c, gap=round(c["gap"], 2)) for c in cand[:100]]}
    if mode == "apply":
        n = 0
        done = set()
        for c in cand:
            key = tuple(sorted((c["from"], c.get("to_vertex", -1)))) if c["kind"] == "corner" else (c["from"],)
            if key in done:
                continue
            done.add(key)
            st.chains[st.next_chain] = np.array([m.V[c["from"]], c["xy"]])
            st.next_chain += 1
            if c["kind"] == "corner":
                st.chains[st.next_chain] = np.array([m.V[c["to_vertex"]], c["xy"]])
                st.next_chain += 1
            n += 1
        rebuild(st)
        res["applied"] = n
        res["faces_now"] = len(st.model.faces)
    return res


def remove_edges(st, chains):
    n = 0
    for c in chains:
        if c in st.chains:
            del st.chains[c]
            n += 1
    rebuild(st)
    return {"removed": n, "faces_now": len(st.model.faces)}


def add_edge(st, points):
    pts = []
    m = st.model
    for p in points:
        if isinstance(p, dict) and "vertex" in p:
            pts.append(m.V[int(p["vertex"])])
        else:
            pts.append(np.asarray(p, float))
    st.chains[st.next_chain] = np.array(pts)
    st.next_chain += 1
    rebuild(st)
    return {"faces_now": len(st.model.faces)}


def do_regularize(st, faces, tol_deg=4.5, axis_deg=None, max_move=3.0):
    return regularize.regularize_faces(st.model, faces, tol_deg=tol_deg, axis_deg=axis_deg, max_move=max_move)


# ------------------------------------------------------------------ calibrate
def calibrate(st, pairs=None, scale=None, cogo_vertices=None, start=None, legs=None, crs_wkid=None):
    """pairs: [{vertex: id | xy: [x,y], ground: [X,Y]}]; or scale: {units_per_inch, crs}; or cogo traverse over vertex ids"""
    m = st.model
    px, gr = [], []
    info = {}
    if cogo_vertices:
        pts = cogo.traverse(start, legs)
        info["closure"] = cogo.closure(pts, legs)
        if len(cogo_vertices) != len(legs):
            raise ValueError("cogo_vertices must list one vertex per leg (polygon corners in traverse order)")
        for vid, g in zip(cogo_vertices, pts[:-1]):
            px.append(m.V[int(vid)])
            gr.append(g)
    for p in (pairs or []):
        px.append(m.V[int(p["vertex"])] if "vertex" in p else np.asarray(p["xy"], float))
        gr.append(p["ground"])
    if px:
        a, res = cogo.fit_affine(px, gr)
        info.update({"residuals": [round(float(r), 3) for r in res], "rms": round(float(np.sqrt(np.mean(res ** 2))), 3),
                     "max": round(float(res.max()), 3), "points": len(px)})
    elif scale:
        k = float(scale["units_per_inch"]) / float(st.info.get("native_dpi", 300.0))
        H = st.gray.shape[0]
        x0, y0 = scale.get("origin", [0.0, 0.0])
        a = [k, 0.0, x0, 0.0, -k, y0 + H * k]
        info["note"] = "plain scale, north assumed page-up"
    else:
        raise ValueError("give pairs, cogo_vertices+start+legs, or scale")
    st.calib = {"affine": a, "crs_wkid": crs_wkid or (scale or {}).get("crs") or None, "info": info}
    info["ground_units_per_pixel"] = round(ground_per_px(st), 6)
    return info


# ------------------------------------------------------------------ QA
def run_qa(st, thr=90.0, offset_tol=1.2, near_tol=6.0):
    m = st.model
    sheet = st.get_sheet()
    labeled_faces = {}
    for fid, lab in m.labels.items():
        labeled_faces.setdefault(lab["layer"], {}).setdefault(lab["group"], []).append(fid)
    groups = {layer: list(gs.values()) for layer, gs in labeled_faces.items()}
    out = {"layers": {}, "issues": []}
    # coverage per polygon layer
    cov = qa.coverage_report(m, groups) if groups else {}
    for layer, r in cov.items():
        out["layers"][layer] = r
        if r.get("overlap_area_px2", 0) > 0.5 or r.get("coverage_valid") is False or r.get("valid_geometry") is False:
            out["issues"].append({"type": "overlap/invalid", "layer": layer, "detail": r})
    # stroke-centre offsets of the boundary segments of labelled faces and labelled edges
    segset = set()
    for fid in m.labels:
        ring = m.faces[fid]["ring"]
        for a, b in zip(ring, ring[1:] + ring[:1]):
            segset.add((min(a, b), max(a, b)))
    for a, b, c in m.segs:
        if c in m.edge_labels:
            segset.add((min(a, b), max(a, b)))
    bad = []
    offs = []
    for a, b in segset:
        r = qa.segment_offsets(sheet, m.V[a], m.V[b], thr=thr)
        if r is None or r["median"] is None:
            continue
        offs.append(abs(r["median"]))
        if abs(r["median"]) > offset_tol or (r["p90"] is not None and r["p90"] > 2.5):
            bad.append({"seg": [int(a), int(b)], "offset_px": round(r["median"], 2), "scatter_px": round(r["p90"], 2),
                        "xy": [round(float(m.V[a][0]), 1), round(float(m.V[a][1]), 1)], "len_px": round(r["len"], 1)})
    if offs:
        out["offset_px"] = {"median": round(float(np.median(offs)), 3), "p95": round(float(np.percentile(offs, 95)), 3), "max": round(float(max(offs)), 3),
                            "segments": len(offs), "flagged": len(bad)}
    bad.sort(key=lambda r: -abs(r["offset_px"]))
    for b in bad[:25]:
        out["issues"].append(dict(b, type="off-centre/crooked edge"))
    # topology limited to labelled geometry
    topo_r = qa.topology_report(m, tol_px=near_tol)
    labelled_chains = set(m.edge_labels)
    face_chains = set()
    for fid in m.labels:
        ring = m.faces[fid]["ring"]
        face_chains.update(c for a, b, c in m.segs if a in ring and b in ring)
    relevant = labelled_chains | face_chains
    near = [n for n in topo_r["near_miss"] if n["to_chain"] in relevant or True]
    out["near_miss_ends"] = len(near)
    for n in near[:25]:
        out["issues"].append(dict(n, type="gap / near-miss end"))
    out["free_ends_total"] = topo_r["free_ends"]
    out["faces"] = {"total": len(m.faces), "labelled": len(m.labels), "unlabelled_big": sum(1 for fid, f in m.faces.items() if fid not in m.labels and f["area"] > 400)}
    out["ok"] = not any(i["type"] in ("overlap/invalid",) for i in out["issues"]) and len([i for i in out["issues"] if i["type"] != "gap / near-miss end"]) == 0 and out["near_miss_ends"] == 0
    return out


def uncovered(st, min_len=90):
    sk = st.skeleton()
    return qa.uncovered_ink(sk, st.model, min_len=min_len)
