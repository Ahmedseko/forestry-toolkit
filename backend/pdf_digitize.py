"""PDF -> GIS digitizing helper behind the MCP pdf_* / digitize_* tools.

One script, one JSON request in (--request) and one JSON summary out (--summary), same
subprocess contract as the other backend scripts. Commands:

  calibrate  render a PDF page to PNG, write a world file + sidecar calibration so pixel
             coordinates map to ground units. Either a plain scale (units_per_inch, or two
             picked scale-bar pixels) or `control_points` - pixels whose ground coordinates
             are known exactly (e.g. parcel corners from COGO) - which fits a full affine and
             so absorbs the scanner's scale/skew error. Reports residuals.
  preview    PNG crop with a labelled pixel grid; optionally `overlay` existing feature
             classes (names inside `out_gdb`) on top so a trace can be checked against the scan
  digitize   pixel (or `ground_coords`) vertices -> point/line/polygon features
  cogo       bearing/distance legs -> line/polygon features, reports misclosure

Pixel coordinates are always those of the full-page render at the calibrated dpi (top-left
origin, x right, y down). `rev` (optional string) keeps several calibrations of one page side
by side. `replace: true` on digitize/cogo empties the target class first (rows only, so a
class that is open in ArcGIS Pro stays usable).

Without control points it assumes the drawing's north is page-up (true for boundary surveys
drawn in plan view) and the page is printed at true scale.
"""
import argparse
import json
import math
import os
import re
import sys

# pypdfium2 isn't in ArcGIS Pro's conda env; it's pip-installed once into this folder.
PYLIBS = os.path.join(os.environ.get("LOCALAPPDATA", ""), "LandTreeAnalyzer", "pylibs")
if os.path.isdir(PYLIBS):
    sys.path.insert(0, PYLIBS)

WORK_DIR = os.path.join(os.environ.get("LOCALAPPDATA", ""), "LandTreeAnalyzer", "pdf")


def _key(pdf, page, rev=None):
    base = "%s_p%d" % (re.sub(r"[^A-Za-z0-9]+", "_", os.path.splitext(os.path.basename(pdf))[0]).strip("_"), page)
    return base + ("_" + re.sub(r"[^A-Za-z0-9]+", "", rev) if rev else "")


def _paths(pdf, page, rev=None):
    k = _key(pdf, page, rev)
    return (os.path.join(WORK_DIR, k + ".png"), os.path.join(WORK_DIR, k + ".pgw"),
            os.path.join(WORK_DIR, k + ".calib.json"))


def _render(pdf, page, dpi):
    try:
        import pypdfium2
    except ImportError:
        raise SystemExit('pypdfium2 is missing. Run once: "%s" -m pip install --target "%s" pypdfium2'
                         % (sys.executable, PYLIBS))
    doc = pypdfium2.PdfDocument(pdf)
    if not 1 <= page <= len(doc):
        raise SystemExit("page %d out of range (PDF has %d page(s))" % (page, len(doc)))
    pg = doc[page - 1]
    return pg.render(scale=dpi / 72.0).to_pil().convert("RGB"), pg.get_size(), len(doc)


def _fit_affine(cps):
    """Least-squares X = a*px + b*py + c ; Y = d*px + e*py + f from >=3 control points."""
    import numpy as np
    if len(cps) < 3:
        raise SystemExit("control_points needs at least 3 points")
    A = np.array([[p["px"][0], p["px"][1], 1.0] for p in cps])
    X = np.array([p["ground"][0] for p in cps])
    Y = np.array([p["ground"][1] for p in cps])
    cx = np.linalg.lstsq(A, X, rcond=None)[0]
    cy = np.linalg.lstsq(A, Y, rcond=None)[0]
    aff = [float(v) for v in (*cx, *cy)]
    res = [math.hypot(aff[0] * p["px"][0] + aff[1] * p["px"][1] + aff[2] - p["ground"][0],
                      aff[3] * p["px"][0] + aff[4] * p["px"][1] + aff[5] - p["ground"][1]) for p in cps]
    return aff, res


def cmd_calibrate(r):
    pdf, page, dpi, rev = r["pdf_path"], int(r.get("page", 1)), float(r.get("dpi", 100)), r.get("rev")
    img, (w_pt, h_pt), n_pages = _render(pdf, page, dpi)
    os.makedirs(WORK_DIR, exist_ok=True)
    png, pgw, calib_path = _paths(pdf, page, rev)
    out = {}

    if "control_points" in r:
        aff, res = _fit_affine(r["control_points"])
        out["control_point_residuals"] = [round(v, 3) for v in res]
        out["rms_residual"] = round(math.sqrt(sum(v * v for v in res) / len(res)), 3)
    else:
        # ground units per pixel: "1 inch = N units" (page is 72 pt/in) or two picked pixels a
        # known distance apart (e.g. the ends of the graphic scale bar).
        if "units_per_inch" in r:
            k = float(r["units_per_inch"]) / dpi
        elif "scale_p1" in r:
            (x1, y1), (x2, y2) = r["scale_p1"], r["scale_p2"]
            k = float(r["scale_distance"]) / math.hypot(x2 - x1, y2 - y1)
        else:
            raise SystemExit("give control_points, units_per_inch, or scale_p1 + scale_p2 + scale_distance")
        x0, y0 = r.get("origin", [0.0, 0.0])  # ground coords of the page's bottom-left corner
        aff = [k, 0.0, x0, 0.0, -k, y0 + img.height * k]

    a, b, c, d, e, f = aff
    img.save(png)
    # world file order A, D, B, E, C, F; C/F locate the *centre* of the top-left pixel
    with open(pgw, "w") as fh:
        fh.write("\n".join(repr(v) for v in (a, d, b, e, a * 0.5 + b * 0.5 + c, d * 0.5 + e * 0.5 + f)))

    wkid = r.get("crs_wkid")
    if wkid:
        import arcpy
        arcpy.management.DefineProjection(png, arcpy.SpatialReference(int(wkid)))

    calib = {"pdf": pdf, "page": page, "dpi": dpi, "affine": aff, "width_px": img.width,
             "height_px": img.height, "crs_wkid": wkid, "png": png}
    with open(calib_path, "w") as fh:
        json.dump(calib, fh)
    out.update({"png": png, "width_px": img.width, "height_px": img.height, "pages_in_pdf": n_pages,
                "ground_units_per_pixel": round(math.sqrt(abs(a * e - b * d)), 6), "affine": aff,
                "calibration": calib_path})
    return out


def _load_calib(r):
    _, _, calib_path = _paths(r["pdf_path"], int(r.get("page", 1)), r.get("rev"))
    if not os.path.exists(calib_path):
        raise SystemExit("PDF page not calibrated yet - run pdf_add_to_map first")
    with open(calib_path) as fh:
        c = json.load(fh)
    if "affine" not in c:  # calibrations written by the first version of this script
        k, x0, y0, H = c["k"], c["x0"], c["y0"], c["height_px"]
        c["affine"] = [k, 0.0, x0, 0.0, -k, y0 + H * k]
    return c


def _to_ground(c, px, py):
    a, b, cc, d, e, f = c["affine"]
    return a * px + b * py + cc, d * px + e * py + f


def _to_pixel(c, x, y):
    a, b, cc, d, e, f = c["affine"]
    det = a * e - b * d
    x, y = x - cc, y - f
    return (e * x - b * y) / det, (-d * x + a * y) / det


def cmd_preview(r):
    from PIL import Image, ImageDraw, ImageFont
    c = _load_calib(r)
    img = Image.open(c["png"]).convert("RGB")

    if r.get("overlay"):
        import arcpy
        dr = ImageDraw.Draw(img, "RGBA")
        palette = [(255, 0, 0), (0, 170, 0), (0, 90, 255), (255, 0, 255), (255, 140, 0), (0, 170, 170), (140, 0, 200)]
        for i, name in enumerate(r["overlay"]):
            col = palette[i % len(palette)] + (255,)
            for (shp,) in arcpy.da.SearchCursor(os.path.join(r["out_gdb"], name), ["SHAPE@"]):
                if shp is None:
                    continue
                if shp.type == "point":
                    x, y = _to_pixel(c, shp.firstPoint.X, shp.firstPoint.Y)
                    dr.ellipse([x - 7, y - 7, x + 7, y + 7], outline=col, width=2)
                    continue
                for part in shp:
                    pl = [_to_pixel(c, p.X, p.Y) for p in part if p]
                    dr.line(pl, fill=col, width=2)

    x0, y0, x1, y1 = r.get("crop") or [0, 0, img.width, img.height]
    x0, y0 = max(0, int(x0)), max(0, int(y0))
    x1, y1 = min(img.width, int(x1)), min(img.height, int(y1))
    crop = img.crop((x0, y0, x1, y1))
    # shrink big crops to max_side, but also zoom small ones (up to 4x) so thin scan text is legible
    scale = min(4.0, float(r.get("max_side", 1600)) / max(crop.size))
    crop = crop.resize((max(1, round(crop.width * scale)), max(1, round(crop.height * scale))))

    step = int(r.get("grid", 100))
    draw = ImageDraw.Draw(crop, "RGBA")
    try:
        font = ImageFont.load_default(size=13)
    except TypeError:  # older Pillow
        font = ImageFont.load_default()
    if step > 0:
        for gx in range((x0 // step + 1) * step, x1, step):
            sx = (gx - x0) * scale
            draw.line([(sx, 0), (sx, crop.height)], fill=(255, 0, 0, 90))
            draw.text((sx + 2, 2), str(gx), fill=(255, 0, 0, 255), font=font)
        for gy in range((y0 // step + 1) * step, y1, step):
            sy = (gy - y0) * scale
            draw.line([(0, sy), (crop.width, sy)], fill=(0, 0, 255, 90))
            draw.text((2, sy + 2), str(gy), fill=(0, 0, 255, 255), font=font)

    out = os.path.join(WORK_DIR, _key(r["pdf_path"], int(r.get("page", 1)), r.get("rev")) + "_preview.png")
    crop.save(out)
    return {"preview_png": out, "crop": [x0, y0, x1, y1], "full_size_px": [c["width_px"], c["height_px"]],
            "grid_step_px": step, "zoom": round(scale, 2)}


_TYPES = {"point": "POINT", "line": "POLYLINE", "polygon": "POLYGON"}


def _write(r, calib, geoms):
    """geoms: [(list_of_ground_xy, attrs)] -> feature class in out_gdb, returns (path, count)."""
    import arcpy
    gdb, name, kind = r["out_gdb"], r["layer_name"], r["geometry"]
    sr = arcpy.SpatialReference(int(calib["crs_wkid"])) if calib.get("crs_wkid") else arcpy.SpatialReference()
    fc = os.path.join(gdb, name)
    # Give `fields` on the FIRST call for a class: adding a field later needs an exclusive
    # schema lock, which fails once the layer is open in Pro. field_types maps name -> DOUBLE/
    # LONG/TEXT (default TEXT).
    types = r.get("field_types") or {}
    attr_keys = sorted({k for _, a in geoms for k in (a or {})} | set(r.get("fields") or []) | set(types))
    if not arcpy.Exists(fc):
        arcpy.management.CreateFeatureclass(gdb, name, _TYPES[kind], spatial_reference=sr)
    existing = {f.name.lower() for f in arcpy.ListFields(fc)}
    missing = [k for k in attr_keys if k.lower() not in existing]
    for k in missing:
        try:
            if types.get(k, "TEXT") == "TEXT":
                arcpy.management.AddField(fc, k, "TEXT", field_length=int((r.get("field_lengths") or {}).get(k, 255)))
            else:
                arcpy.management.AddField(fc, k, types[k])
        except arcpy.ExecuteError:
            raise SystemExit("cannot add field %r to %s (layer is open in Pro - pass all `fields` on the first "
                             "call, or use a new layer_name). Nothing was changed." % (k, name))
    if r.get("replace"):
        # rows only - TruncateTable/Delete need a schema lock, which fails while Pro has it open
        with arcpy.da.UpdateCursor(fc, ["OID@"]) as cur:
            for _ in cur:
                cur.deleteRow()

    def val(k, v):
        t = types.get(k, "TEXT")
        if v in (None, ""):
            return None
        return float(v) if t == "DOUBLE" else int(v) if t in ("LONG", "SHORT") else str(v)

    with arcpy.da.InsertCursor(fc, ["SHAPE@"] + attr_keys) as cur:
        for pts, attrs in geoms:
            pa = [arcpy.Point(x, y) for x, y in pts]
            if kind == "point":
                shape = arcpy.PointGeometry(pa[0], sr)
            elif kind == "line":
                shape = arcpy.Polyline(arcpy.Array(pa), sr)
            else:
                if pts[0] != pts[-1]:
                    pa.append(pa[0])
                shape = arcpy.Polygon(arcpy.Array(pa), sr)
            cur.insertRow([shape] + [val(k, (attrs or {}).get(k)) for k in attr_keys])
    return fc, len(geoms)


# ---- snapping: refine a rough hand-read trace onto the ink actually drawn on the scan ----

def _darkness(c):
    import numpy as np
    from PIL import Image
    from scipy import ndimage as ndi
    g = np.asarray(Image.open(c["png"]).convert("L"), dtype=float)
    return ndi.gaussian_filter(255.0 - g, 0.7)


def _sample(d, xy):
    """Bilinear darkness at (x, y) in page-pixel coords (pixel centres sit at +0.5)."""
    from scipy import ndimage as ndi
    return ndi.map_coordinates(d, [xy[:, 1] - 0.5, xy[:, 0] - 0.5], order=1, mode="nearest")


def _fit_segment(d, p, q, search, step=1.5, thr=60.0):
    """Fit the drawn line near the rough segment p->q. Returns (origin, direction) or None.

    Samples along p->q; at each sample looks across the segment (+-search px) for the dark ridge
    nearest the rough line, takes its sub-pixel centre, then fits offset = a + b*t robustly so
    hatch ticks, text and gaps in dashed lines don't drag the result.
    """
    import numpy as np
    L = float(np.hypot(*(q - p)))
    if L < 4:
        return None
    u = (q - p) / L
    n = np.array([-u[1], u[0]])
    ts = np.arange(1.0, L - 1.0, step)
    offs = np.arange(-search, search + 1e-9, 0.5)
    pts = p + ts[:, None, None] * u + offs[None, :, None] * n
    prof = _sample(d, pts.reshape(-1, 2)).reshape(len(ts), len(offs))
    xs, ys = [], []
    for i, row in enumerate(prof):
        k = np.where((row[1:-1] >= row[:-2]) & (row[1:-1] > row[2:]) & (row[1:-1] > thr))[0] + 1
        if not len(k):
            continue
        j = k[np.argmin(np.abs(offs[k]) - 0.02 * row[k])]
        w = np.abs(offs - offs[j]) <= 1.5
        xs.append(ts[i])
        ys.append(float((offs[w] * row[w]).sum() / row[w].sum()))
    if len(xs) < max(4, 0.2 * len(ts)):
        return None
    xs, ys = np.array(xs), np.array(ys)
    keep = np.ones(len(xs), bool)
    a, b = float(np.median(ys)), 0.0
    for _ in range(5):
        if keep.sum() >= 3:
            b, a = np.polyfit(xs[keep], ys[keep], 1)
        res = np.abs(ys - (a + b * xs))
        keep = res <= max(0.7, 2.0 * float(np.median(res[keep])) if keep.any() else 0.7)
    if keep.sum() < 3:
        return None
    return p + n * a, u + n * b


def _snap_feature(d, pts, closed, search, thr=60.0):
    import numpy as np
    P = [np.array(p, float) for p in pts]
    if closed and not np.allclose(P[0], P[-1]):
        P.append(P[0].copy())
    n = len(P) - 1
    segs = [_fit_segment(d, P[i], P[i + 1], search, thr=thr) for i in range(n)]

    def proj(s, pt):
        if s is None:
            return pt
        o, v = s
        return o + v * (np.dot(pt - o, v) / np.dot(v, v))

    def meet(s1, s2, pt):
        if s1 is None or s2 is None:
            return proj(s1 if s2 is None else s2, pt)
        (o1, v1), (o2, v2) = s1, s2
        cr = v1[0] * v2[1] - v1[1] * v2[0]
        if abs(cr) / (np.hypot(*v1) * np.hypot(*v2)) < 0.17:  # nearly collinear: no stable intersection
            return (proj(s1, pt) + proj(s2, pt)) / 2
        t = ((o2[0] - o1[0]) * v2[1] - (o2[1] - o1[1]) * v2[0]) / cr
        x = o1 + v1 * t
        return x if np.hypot(*(x - pt)) <= 3 * search else (proj(s1, pt) + proj(s2, pt)) / 2

    out = []
    if closed:
        for k in range(n):
            out.append(meet(segs[(k - 1) % n], segs[k], P[k]))
        out.append(out[0].copy())
    else:
        out.append(proj(segs[0], P[0]))
        for k in range(1, n):
            out.append(meet(segs[k - 1], segs[k], P[k]))
        out.append(proj(segs[n - 1], P[n]))
    shift = [float(np.hypot(*(a - b))) for a, b in zip(out, P)]
    return [tuple(map(float, v)) for v in out], {"max_shift_px": round(max(shift), 2), "segments_unfitted": sum(s is None for s in segs)}


def _snap_point(d, pt, radius=8.0, thr=110.0):
    """Centre of the dark blob (filled dot, ring) nearest the rough point; unchanged if none/ambiguous."""
    import numpy as np
    from scipy import ndimage as ndi
    x0, y0 = int(pt[0] - radius - 6), int(pt[1] - radius - 6)
    win = d[max(0, y0):y0 + int(2 * radius + 12), max(0, x0):x0 + int(2 * radius + 12)]
    lab, nl = ndi.label(win > thr)
    if nl == 0:
        return tuple(pt), {"shift_px": 0.0, "snapped": False}
    cx, cy = pt[0] - max(0, x0) - 0.5, pt[1] - max(0, y0) - 0.5
    best = None
    for i in range(1, nl + 1):
        ys, xs = np.nonzero(lab == i)
        dist = float(np.min(np.hypot(xs - cx, ys - cy)))
        if dist <= radius * 0.6 and 6 <= len(xs) <= 500 and (best is None or dist < best[0]):
            best = (dist, xs.mean() + max(0, x0) + 0.5, ys.mean() + max(0, y0) + 0.5)
    if best is None:
        return tuple(pt), {"shift_px": 0.0, "snapped": False}
    sh = float(np.hypot(best[1] - pt[0], best[2] - pt[1]))
    return (best[1], best[2]), {"shift_px": round(sh, 2), "snapped": True}


def cmd_digitize(r):
    c = _load_calib(r)
    report = []
    if r.get("snap") and not r.get("ground_coords"):
        d = _darkness(c)
        search = float(r.get("snap_search", 5))
        thr = float(r.get("snap_thr", 60))  # lower for faint grey lines (setbacks, adjoiners)
        for i, f in enumerate(r["features"]):
            if r["geometry"] == "point":
                f["points"] = [_snap_point(d, f["points"][0], search + 3)[0]] if f.get("snap", True) else f["points"]
                continue
            if f.get("snap", True) is False:
                continue
            f["points"], rep = _snap_feature(d, f["points"], r["geometry"] == "polygon", search, thr)
            if rep["max_shift_px"] > 1.5 * search or rep["segments_unfitted"]:
                report.append({"feature": i, **rep})
    conv = (lambda px, py: (px, py)) if r.get("ground_coords") else (lambda px, py: _to_ground(c, px, py))
    geoms = [([conv(px, py) for px, py in f["points"]], f.get("attributes")) for f in r["features"]]
    if r["geometry"] == "line" and any(len(g) < 2 for g, _ in geoms):
        raise SystemExit("a line needs at least 2 points")
    if r["geometry"] == "polygon" and any(len(g) < 3 for g, _ in geoms):
        raise SystemExit("a polygon needs at least 3 points")
    fc, n = _write(r, c, geoms)
    out = {"output_fc": fc, "features_written": n}
    if report:
        out["snap_warnings"] = report  # features whose snap moved far or left a segment unfitted
    return out


_BEARING = re.compile(r"^\s*([NS])\s*(\d+)\D+?(\d+)\D+?(\d+(?:\.\d+)?)\D*?([EW])\s*$", re.I)


def bearing_to_azimuth(text):
    """S 88°16'11\" E -> azimuth degrees clockwise from north. Tolerates ° ' \" - and spaces."""
    m = _BEARING.match(text)
    if not m:
        raise SystemExit("cannot parse bearing %r (expected like S 88°16'11\" E)" % text)
    ns, d, mi, s, ew = m.group(1).upper(), int(m.group(2)), int(m.group(3)), float(m.group(4)), m.group(5).upper()
    ang = d + mi / 60.0 + s / 3600.0
    if ang > 90:
        raise SystemExit("bearing angle over 90 deg: %r" % text)
    return {"NE": ang, "SE": 180 - ang, "SW": 180 + ang, "NW": 360 - ang}[ns + ew]


def run_legs(start, legs):
    pts = [tuple(start)]
    for leg in legs:
        az = math.radians(bearing_to_azimuth(leg["bearing"]))
        d = float(leg["distance"])
        pts.append((pts[-1][0] + d * math.sin(az), pts[-1][1] + d * math.cos(az)))
    return pts


def cmd_cogo(r):
    c = _load_calib(r)
    start = _to_ground(c, *r["start_px"]) if "start_px" in r else r["start"]
    pts = run_legs(start, r["legs"])
    out = {}
    if r["geometry"] == "polygon":
        mis = math.hypot(pts[-1][0] - pts[0][0], pts[-1][1] - pts[0][1])
        perim = sum(float(l["distance"]) for l in r["legs"])
        out["misclosure"] = round(mis, 3)
        out["perimeter"] = round(perim, 2)
        out["precision"] = "1:%d" % (perim / mis) if mis > 1e-9 else "exact"
        # shoelace area on the *as-closed* ring (last point snapped to the first)
        ring = pts[:-1] + [pts[0]]
        out["area_sq_units"] = round(abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(ring, ring[1:]))) / 2, 2)
        pts = ring
    fc, n = _write(r, c, [(pts, r.get("attributes"))])
    out.update({"output_fc": fc, "features_written": n, "vertices_ground": [[round(x, 3), round(y, 3)] for x, y in pts]})
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--request", required=True)
    ap.add_argument("--summary", required=True)
    a = ap.parse_args()
    with open(a.request) as f:
        req = json.load(f)
    result = {"calibrate": cmd_calibrate, "preview": cmd_preview,
              "digitize": cmd_digitize, "cogo": cmd_cogo}[req["cmd"]](req)
    with open(a.summary, "w") as f:
        json.dump(result, f)


if __name__ == "__main__":
    main()
