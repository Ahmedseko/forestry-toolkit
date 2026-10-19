"""PDF -> GIS digitizing helper behind the MCP pdf_* / digitize_* tools.

One script, one JSON request in (--request) and one JSON summary out (--summary), same
subprocess contract as the other backend scripts. Commands:

  calibrate  render a PDF page to PNG, write a world file + sidecar calibration so pixel
             coordinates map to ground units (ground y is up, origin = page bottom-left)
  preview    PNG crop with a labelled pixel grid, for reading coordinates off the scan
  digitize   pixel vertices -> point/line/polygon features (appends if the class exists)
  cogo       bearing/distance legs -> line/polygon features, reports misclosure

Pixel coordinates are always those of the full-page render at the calibrated dpi.
Assumes the drawing's north is page-up (true for boundary surveys drawn in plan view); a
scan that is visibly rotated/skewed needs a real georeference instead.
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


def _key(pdf, page):
    return "%s_p%d" % (re.sub(r"[^A-Za-z0-9]+", "_", os.path.splitext(os.path.basename(pdf))[0]).strip("_"), page)


def _paths(pdf, page):
    k = _key(pdf, page)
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


def cmd_calibrate(r):
    pdf, page, dpi = r["pdf_path"], int(r.get("page", 1)), float(r.get("dpi", 100))
    img, (w_pt, h_pt), n_pages = _render(pdf, page, dpi)
    os.makedirs(WORK_DIR, exist_ok=True)
    png, pgw, calib_path = _paths(pdf, page)

    # ground units per pixel: either "1 inch = N units" (page is 72 pt/in) or two picked
    # pixels a known distance apart (e.g. the ends of the graphic scale bar).
    if "units_per_inch" in r:
        k = float(r["units_per_inch"]) / dpi
    elif "scale_p1" in r:
        (x1, y1), (x2, y2) = r["scale_p1"], r["scale_p2"]
        k = float(r["scale_distance"]) / math.hypot(x2 - x1, y2 - y1)
    else:
        raise SystemExit("give units_per_inch, or scale_p1 + scale_p2 + scale_distance")

    x0, y0 = r.get("origin", [0.0, 0.0])  # ground coords of the page's bottom-left corner
    img.save(png)
    # world file: pixel size, rotation terms, then the *centre* of the top-left pixel
    with open(pgw, "w") as f:
        f.write("\n".join(repr(v) for v in (k, 0.0, 0.0, -k, x0 + k / 2, y0 + img.height * k - k / 2)))

    wkid = r.get("crs_wkid")
    if wkid:
        import arcpy
        arcpy.management.DefineProjection(png, arcpy.SpatialReference(int(wkid)))

    calib = {"pdf": pdf, "page": page, "dpi": dpi, "k": k, "x0": x0, "y0": y0,
             "width_px": img.width, "height_px": img.height, "crs_wkid": wkid, "png": png}
    with open(calib_path, "w") as f:
        json.dump(calib, f)
    return {"png": png, "width_px": img.width, "height_px": img.height, "pages_in_pdf": n_pages,
            "ground_units_per_pixel": k, "calibration": calib_path}


def _load_calib(r):
    _, _, calib_path = _paths(r["pdf_path"], int(r.get("page", 1)))
    if not os.path.exists(calib_path):
        raise SystemExit("PDF page not calibrated yet - run pdf_add_to_map first")
    with open(calib_path) as f:
        return json.load(f)


def _to_ground(c, px, py):
    return c["x0"] + px * c["k"], c["y0"] + (c["height_px"] - py) * c["k"]


def cmd_preview(r):
    from PIL import Image, ImageDraw, ImageFont
    c = _load_calib(r)
    img = Image.open(c["png"]).convert("RGB")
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
    for gx in range((x0 // step + 1) * step, x1, step):
        sx = (gx - x0) * scale
        draw.line([(sx, 0), (sx, crop.height)], fill=(255, 0, 0, 90))
        draw.text((sx + 2, 2), str(gx), fill=(255, 0, 0, 255), font=font)
    for gy in range((y0 // step + 1) * step, y1, step):
        sy = (gy - y0) * scale
        draw.line([(0, sy), (crop.width, sy)], fill=(0, 0, 255, 90))
        draw.text((2, sy + 2), str(gy), fill=(0, 0, 255, 255), font=font)

    out = os.path.join(WORK_DIR, _key(r["pdf_path"], int(r.get("page", 1))) + "_preview.png")
    crop.save(out)
    return {"preview_png": out, "crop": [x0, y0, x1, y1], "full_size_px": [c["width_px"], c["height_px"]],
            "grid_step_px": step, "ground_units_per_pixel": c["k"]}


_TYPES = {"point": "POINT", "line": "POLYLINE", "polygon": "POLYGON"}


def _write(r, calib, geoms):
    """geoms: [(list_of_ground_xy, attrs)] -> feature class in out_gdb, returns count written."""
    import arcpy
    gdb, name, kind = r["out_gdb"], r["layer_name"], r["geometry"]
    sr = arcpy.SpatialReference(int(calib["crs_wkid"])) if calib.get("crs_wkid") else arcpy.SpatialReference()
    fc = os.path.join(gdb, name)
    attr_keys = sorted({k for _, a in geoms for k in (a or {})})
    if not arcpy.Exists(fc):
        arcpy.management.CreateFeatureclass(gdb, name, _TYPES[kind], spatial_reference=sr)
    existing = {f.name.lower() for f in arcpy.ListFields(fc)}
    for k in attr_keys:
        if k.lower() not in existing:
            arcpy.management.AddField(fc, k, "TEXT", field_length=255)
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
            cur.insertRow([shape] + [str((attrs or {}).get(k, "")) for k in attr_keys])
    return fc, len(geoms)


def cmd_digitize(r):
    c = _load_calib(r)
    geoms = [([_to_ground(c, px, py) for px, py in f["points"]], f.get("attributes")) for f in r["features"]]
    if r["geometry"] == "line" and any(len(g) < 2 for g, _ in geoms):
        raise SystemExit("a line needs at least 2 points")
    if r["geometry"] == "polygon" and any(len(g) < 3 for g, _ in geoms):
        raise SystemExit("a polygon needs at least 3 points")
    fc, n = _write(r, c, geoms)
    return {"output_fc": fc, "features_written": n}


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
