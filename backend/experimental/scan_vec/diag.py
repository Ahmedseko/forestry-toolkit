import sys, json, math, numpy as np, os
sp = os.path.dirname(os.path.abspath(__file__))   # sibling modules (nv, vec2, atlas, ...) live next to this file
sys.path.insert(0, sp)
import nv, arcpy, shapely
from shapely import wkt
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union
from scipy import ndimage as ndi

AFF = [0.133613, 0.000678, -2.066677, 0.000964, -0.133295, 718.90899]   # native px -> ground (ft)
a, b, c, d, e, f = AFF; DET = a * e - b * d
def g2p(X, Y):
    x = X - c; y = Y - f
    return ((e * x - b * y) / DET, (-d * x + a * y) / DET)
def geom_px(sh):
    return shapely.transform(sh, lambda arr: np.array([g2p(x, y) for x, y in arr]))

GDB = os.environ.get("SCAN_VEC_GDB", r"C:\path\to\your_project.gdb")   # job-specific: set SCAN_VEC_GDB
LAY = ["SV_Parcel", "SV_BoundaryCalls", "SV_Roads", "SV_Concrete", "SV_Asphalt", "SV_Utilities", "SV_Adjoiners", "SV_Setbacks", "SV_Buildings"]
sc = nv.Scan()
ink = sc.ink
dist = ndi.distance_transform_edt(~ink).astype(np.float32)   # px to nearest ink

feats = []   # (layer, idx, shapely geom in px, attrs)
for lay in LAY:
    fc = GDB + "\\" + lay
    fields = [f.name for f in arcpy.ListFields(fc) if f.type not in ("OID", "Geometry")]
    with arcpy.da.SearchCursor(fc, ["SHAPE@WKT"] + fields) as cur:
        for i, row in enumerate(cur):
            g = wkt.loads(row[0].replace(" NAN", ""))
            if g.geom_type == "MultiLineString":
                from shapely.ops import linemerge
                g = linemerge(g)
            feats.append((lay, i, geom_px(g), dict(zip(fields, row[1:]))))
print("loaded", len(feats), "features")

def boundary_lines(g):
    if g.geom_type == "Polygon":
        return [g.exterior]
    if g.geom_type.startswith("Multi"):
        out = []
        for part in g.geoms:
            out += boundary_lines(part)
        return out
    return [g]

# ---------- 1. on-ink accuracy
print("\n=== 1. distance of each digitized path to the drawn ink (native px; 1 px = 0.133 ft) ===")
print("%-17s %3s %-22s %7s %7s %7s  %s" % ("layer", "idx", "kind/label", "len_ft", "med_px", "p90_px", "on-ink<=1.5px"))
bad = []
for lay, i, g, at in feats:
    pts = []
    for ln in boundary_lines(g):
        L = ln.length
        for s in np.arange(0, L, 2.0):
            p = ln.interpolate(s); pts.append((p.x, p.y))
    pts = np.array(pts)
    xi = np.clip(np.round(pts[:, 0] - 0.5).astype(int), 0, sc.w - 1); yi = np.clip(np.round(pts[:, 1] - 0.5).astype(int), 0, sc.h - 1)
    dd = dist[yi, xi]
    near = dd[dd <= 12]                       # stations that have ink nearby (dashed lines have gaps)
    frac_near = len(near) / max(1, len(dd))
    med = float(np.median(near)) if len(near) else float("nan")
    p90 = float(np.percentile(near, 90)) if len(near) else float("nan")
    onink = float((dd <= 1.5).mean())
    L_ft = sum(l.length for l in boundary_lines(g)) * 0.1334
    name = str(at.get("kind") or at.get("type") or at.get("name") or at.get("call_no") or "")[:22]
    print("%-17s %3d %-22s %7.1f %7.2f %7.2f  %.0f%%  (ink within 12px: %.0f%%)" % (lay, i, name, L_ft, med, p90, 100 * onink, 100 * frac_near))
    if p90 > 3.0 or frac_near < 0.6:
        bad.append((lay, i, name, p90, frac_near))
print("\nfeatures with p90 > 3 px (0.4 ft) or <60% of the path on/near ink:", len(bad))

# ---------- 2. overlaps
print("\n=== 2. overlaps ===")
bl = [(l, i, g, at) for l, i, g, at in feats if l == "SV_Buildings"]
n_ov = 0
for x in range(len(bl)):
    for y in range(x + 1, len(bl)):
        inter = bl[x][2].intersection(bl[y][2])
        if inter.area * 0.1334 ** 2 > 0.5:
            n_ov += 1
            print("  building overlap: #%d %s (%s) x #%d %s (%s): %.1f sq ft" % (bl[x][1], bl[x][3]["type"], bl[x][3]["note"][:25], bl[y][1], bl[y][3]["type"], bl[y][3]["note"][:25], inter.area * 0.1334 ** 2))
print("building overlaps > 0.5 sq ft:", n_ov)
n_lo = 0
for lay in ("SV_Concrete", "SV_Roads", "SV_Adjoiners", "SV_Asphalt", "SV_Setbacks", "SV_Utilities"):
    ll = [(i, g) for l, i, g, at in feats if l == lay]
    for x in range(len(ll)):
        for y in range(x + 1, len(ll)):
            if ll[x][1].buffer(1.5).intersection(ll[y][1]).length * 0.1334 > 1.0:   # > 1 ft of one line running inside 0.2 ft of the other
                n_lo += 1
                print("  %s: line #%d and #%d run on top of each other for %.1f ft" % (lay, ll[x][0], ll[y][0], ll[x][1].buffer(1.5).intersection(ll[y][1]).length * 0.1334))
print("line-on-line overlaps within a layer:", n_lo)

# ---------- 3. gaps / dangles (endpoint close to, but not on, another line of the same drawing group)
print("\n=== 3. near-miss endpoints (gap or overshoot between 0.3 and 4 ft) ===")
lines = [(l, i, g) for l, i, g, at in feats if g.geom_type == "LineString" and l in ("SV_Concrete", "SV_Roads", "SV_Asphalt", "SV_Utilities", "SV_Adjoiners", "SV_BoundaryCalls")]
allg = [(l, i, g) for l, i, g, at in feats if l in ("SV_Concrete", "SV_Roads", "SV_Asphalt", "SV_Utilities", "SV_Adjoiners", "SV_BoundaryCalls", "SV_Buildings", "SV_Parcel")]
n_gap = 0
for l, i, g in lines:
    for end in (Point(g.coords[0]), Point(g.coords[-1])):
        best = None
        for l2, i2, g2 in allg:
            if (l2, i2) == (l, i):
                continue
            dd = end.distance(g2.boundary if g2.geom_type == "Polygon" else g2) * 0.1334
            if best is None or dd < best[0]:
                best = (dd, l2, i2)
        if best and 0.3 < best[0] < 4.0:
            n_gap += 1
            if n_gap <= 25:
                print("  %s #%d endpoint is %.2f ft from %s #%d" % (l, i, best[0], best[1], best[2]))
print("near-miss endpoints:", n_gap)

# ---------- 4. uncovered ink
print("\n=== 4. ink not covered by any digitized feature ===")
cov = np.zeros(ink.shape, np.uint8)
import cv2
for lay, i, g, at in feats:
    for ln in boundary_lines(g):
        pts = np.array(ln.coords, np.float32)
        cv2.polylines(cov, [np.round(pts - 0.5).astype(np.int32)], False, 255, 25)   # +/- ~12 px corridor
# thin ink only: drop big blobs (text is small blobs too; keep length-based filter on skeleton)
from skimage.morphology import skeletonize
small = ink.copy()
sk = skeletonize(small)
sk[cov > 0] = False
lab, n = ndi.label(sk, structure=np.ones((3, 3)))
sizes = ndi.sum(sk, lab, range(1, n + 1))
keep = [k + 1 for k, s in enumerate(sizes) if s >= 90]   # >= 90 px of skeleton (12 ft)
print("uncovered skeleton components >= 90 px:", len(keep))
mask = np.isin(lab, keep)
np.save(sp + r"\uncovered.npy", mask)
img = cv2.cvtColor(sc.g, cv2.COLOR_GRAY2BGR)
big = cv2.dilate(mask.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
img[big] = (0, 0, 255)
cv2.imwrite(sp + r"\uncovered.png", cv2.resize(img[500:4300, 1300:5600], None, fx=0.4, fy=0.4, interpolation=cv2.INTER_AREA))
print("saved uncovered.png")

