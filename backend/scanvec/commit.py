"""scanvec.commit - write labelled faces / edges / points to a file geodatabase (arcpy) with exact shared vertices."""
import math
import os
import numpy as np
import cv2
import shapely
from shapely.geometry import Polygon, MultiPolygon, LineString, Point
from shapely.ops import unary_union, linemerge

from .ops import to_ground

TYPES = {"polygon": "POLYGON", "line": "POLYLINE", "point": "POINT"}


def _poly_ground(st, fid):
    m = st.model
    f = m.faces[fid]
    ext = to_ground(st, m.V[f["ring"]])
    holes = [to_ground(st, m.V[h]) for h in f["holes"]]
    return Polygon(ext, holes)


def _symbol_center(gray, xy, r=26):
    x, y = int(xy[0]), int(xy[1])
    x0, y0 = max(0, x - r - 10), max(0, y - r - 10)
    w = cv2.GaussianBlur(np.ascontiguousarray(gray[y0:y + r + 11, x0:x + r + 11]), (5, 5), 1.2)
    cs = cv2.HoughCircles(w, cv2.HOUGH_GRADIENT, 1, 6, param1=110, param2=13, minRadius=8, maxRadius=34)
    if cs is None:
        return None
    best = None
    for cx, cy, rad in cs[0]:
        X, Y = cx + x0 + .5, cy + y0 + .5
        d = math.hypot(X - xy[0], Y - xy[1])
        if d <= r and (best is None or d < best[0]):
            best = (d, X, Y)
    return None if best is None else (best[1], best[2])


def commit(st, out_gdb, layers=None, replace=True, field_types=None):
    import arcpy
    m = st.model
    if st.calib is None:
        raise ValueError("sheet is not calibrated - run scan_calibrate first")
    wkid = st.calib.get("crs_wkid")
    sr = arcpy.SpatialReference(int(wkid)) if wkid else None   # None = unreferenced local drawing
    field_types = field_types or {}
    feats = {}                           # layer -> (geom type, [(shapely geometry, attrs)])
    for fid, lab in m.labels.items():
        if layers and lab["layer"] not in layers:
            continue
        feats.setdefault(lab["layer"], ("polygon", {}))
    # polygons: one feature per group (dissolve) or per face
    poly_groups = {}
    for fid, lab in m.labels.items():
        if layers and lab["layer"] not in layers:
            continue
        key = (lab["layer"], lab["group"] if lab.get("dissolve", True) else "face%d" % fid)
        poly_groups.setdefault(key, {"attrs": lab["attrs"], "faces": []})["faces"].append(fid)
    out = {}
    for (layer, _), g in poly_groups.items():
        u = unary_union([_poly_ground(st, f) for f in g["faces"]])
        parts = [u] if u.geom_type == "Polygon" else [p for p in u.geoms if p.geom_type == "Polygon"]
        for p in parts:
            out.setdefault(layer, ["polygon", []])[1].append((p, g["attrs"]))
    # lines
    line_groups = {}
    for cid, lab in m.edge_labels.items():
        if layers and lab["layer"] not in layers:
            continue
        key = (lab["layer"], lab["group"] if lab.get("join", True) else "edge%d" % cid)
        line_groups.setdefault(key, {"attrs": lab["attrs"], "chains": []})["chains"].append(cid)
    bychain = {}
    for a, b, c in m.segs:
        bychain.setdefault(c, []).append(LineString([to_ground(st, m.V[a]), to_ground(st, m.V[b])]))
    for (layer, _), g in line_groups.items():
        segs = [s for c in g["chains"] for s in bychain.get(c, [])]
        if not segs:
            continue
        merged = linemerge(segs)
        parts = [merged] if merged.geom_type == "LineString" else list(merged.geoms)
        for p in parts:
            out.setdefault(layer, ["line", []])[1].append((p, g["attrs"]))
    # points
    gray = np.asarray(st.gray)
    for pt in getattr(st, "points", []) or []:
        if layers and pt["layer"] not in layers:
            continue
        xy = pt["xy"]
        if pt.get("snap"):
            c = _symbol_center(gray, xy)
            if c is not None:
                xy = [c[0], c[1]]
        gxy = to_ground(st, np.array(xy))
        out.setdefault(pt["layer"], ["point", []])[1].append((Point(float(gxy[0]), float(gxy[1])), pt["attrs"]))
    report = {}
    for layer, (gtype, items) in out.items():
        fc = os.path.join(out_gdb, layer)
        keys = sorted({k for _, a in items for k in a})
        if not arcpy.Exists(fc):
            if sr is not None:
                arcpy.management.CreateFeatureclass(out_gdb, layer, TYPES[gtype], spatial_reference=sr)
            else:
                arcpy.management.CreateFeatureclass(out_gdb, layer, TYPES[gtype])
        existing = {f.name.lower() for f in arcpy.ListFields(fc)}
        for k in keys:
            if k.lower() not in existing:
                try:
                    t = field_types.get(k, "TEXT")
                    if t == "TEXT":
                        arcpy.management.AddField(fc, k, "TEXT", field_length=255)
                    else:
                        arcpy.management.AddField(fc, k, t)
                except arcpy.ExecuteError:
                    raise RuntimeError("cannot add field %r to %s (layer open in Pro?) - use a new layer name" % (k, layer))
        if replace:
            with arcpy.da.UpdateCursor(fc, ["OID@"]) as cur:
                for _ in cur:
                    cur.deleteRow()
        with arcpy.da.InsertCursor(fc, ["SHAPE@WKT"] + keys) as cur:
            for g, a in items:
                vals = []
                for k in keys:
                    v = a.get(k)
                    t = field_types.get(k, "TEXT")
                    vals.append(None if v in (None, "") else (float(v) if t == "DOUBLE" else int(v) if t in ("LONG", "SHORT") else str(v)))
                cur.insertRow([g.wkt] + vals)
        # read-back check
        n = int(arcpy.management.GetCount(fc)[0])
        exp_area = sum(g.area for g, _ in items) if gtype == "polygon" else None
        got_area = None
        if gtype == "polygon":
            got_area = 0.0
            with arcpy.da.SearchCursor(fc, ["SHAPE@"]) as cur:
                for (sh,) in cur:
                    got_area += sh.area
        report[layer] = {"type": gtype, "features": len(items), "rows_in_class": n, "area_expected": None if exp_area is None else round(exp_area, 3),
                         "area_read_back": None if got_area is None else round(got_area, 3)}
    return report
