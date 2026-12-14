import sys, os, json, math, numpy as np
sp = os.path.dirname(os.path.abspath(__file__))   # sibling modules (nv, vec2, atlas, ...) live next to this file
sys.path.insert(0, sp)
import nv, vec2, cv2, arcpy, shapely
from shapely import wkt
from shapely.geometry import LineString, Point, Polygon, MultiPolygon
from scipy import ndimage as ndi

AFF = [0.133613, 0.000678, -2.066677, 0.000964, -0.133295, 718.90899]   # native px -> ground ft
a_, b_, c_, d_, e_, f_ = AFF
DET = a_ * e_ - b_ * d_
GDB = os.environ.get("SCAN_VEC_GDB", r"C:\path\to\your_project.gdb")   # job-specific: set SCAN_VEC_GDB


def g2p(X, Y):
    x = X - c_; y = Y - f_
    return ((e_ * x - b_ * y) / DET, (-d_ * x + a_ * y) / DET)


def p2g(x, y):
    return (a_ * x + b_ * y + c_, d_ * x + e_ * y + f_)


def read_layer(name):
    fc = GDB + "\\" + name
    fields = [f.name for f in arcpy.ListFields(fc) if f.type not in ("OID", "Geometry") and not f.name.lower().startswith("shape")]
    out = []
    with arcpy.da.SearchCursor(fc, ["OID@", "SHAPE@"] + fields) as cur:
        for row in cur:
            sh = row[1]
            parts = []
            if sh.type == "point":
                parts.append([g2p(sh.firstPoint.X, sh.firstPoint.Y)])
            else:
                for part in sh:
                    parts.append([g2p(p.X, p.Y) for p in part if p])
            out.append({"oid": row[0], "type": sh.type, "parts": parts, "attrs": dict(zip(fields, row[2:]))})
    return out


def qa_native(sc, crop, polylines, path, zoom=2.0, color=(0, 0, 255), extra=None, w=1):
    """crop=(x0,y0,x1,y1) native px; polylines list of Nx2 arrays; draws 1px lines over the scan"""
    x0, y0, x1, y1 = [int(v) for v in crop]
    img = cv2.cvtColor(sc.g[y0:y1, x0:x1], cv2.COLOR_GRAY2BGR)
    img = cv2.resize(img, None, fx=zoom, fy=zoom, interpolation=cv2.INTER_CUBIC)
    for pl, col in [(p, color) for p in polylines] + (extra or []):
        pts = (np.array(pl) - [x0, y0]) * zoom
        cv2.polylines(img, [np.round(pts).astype(np.int32)], False, col, w, cv2.LINE_AA)
    cv2.imwrite(path, img)
