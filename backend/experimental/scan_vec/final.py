from common import *
import match, vec2, pickle
from cent import centered
sc = nv.Scan()
S = 0.1334
base = pickle.load(open(sp + r"\rl.pkl", "rb"))       # (layer, oid) -> refined line (native px)

# ---- 1. features that need different handling
guides = {}
for lay in ("SV_Concrete", "SV_Roads", "SV_Asphalt", "SV_Utilities", "SV_Adjoiners", "SV_Setbacks"):
    for f in read_layer(lay):
        guides[(lay, f["oid"])] = (np.array(f["parts"][0]), f["attrs"])

lines = {k: {"pts": [tuple(p) for p in v["points"]], "attrs": v["attrs"], "how": "atlas"} for k, v in base.items()}

# closed rings drawn as lines (concrete pad): rebuild as a closed polygon so the ring really closes
for k, (g, at) in guides.items():
    if k in lines and np.hypot(*(g[0] - g[-1])) < 6 and len(g) >= 4:
        r = match.refine(sc, g, closed=True, thr=90.0, ang_tol=6.0, dist_tol=10.0)
        lines[k] = {"pts": r["points"], "attrs": at, "how": "closed ring"}

faint = {  # thr, halfw, maxgap
    ("SV_Roads", 15): (70.0, 14, 70),
    ("SV_Adjoiners", 14): (20.0, 16, 50),
    ("SV_Setbacks", 1): (14.0, 18, 70), ("SV_Setbacks", 2): (14.0, 18, 70), ("SV_Setbacks", 3): (14.0, 18, 70), ("SV_Setbacks", 4): (14.0, 18, 70),
}
for k, (thr, hw, mg) in faint.items():
    if k not in guides:
        # setback oids may start at a different number: take layer order
        continue
    g, at = guides[k]
    r = vec2.refine_polyline(sc, g, thr=thr, halfw=hw, maxgap=mg, merge=True)
    lines[k] = {"pts": r["points"], "attrs": at, "how": "ridge thr=%g" % thr}
_sb = pickle.load(open(sp + r"\sb.pkl", "rb"))
for oid, pts in _sb.items():
    lines[("SV_Setbacks", oid)] = {"pts": [tuple(map(float, p)) for p in pts], "attrs": guides[("SV_Setbacks", oid)][1], "how": "faint atlas thr=14"}
print("setback oids in gdb:", sorted(k[1] for k in guides if k[0] == "SV_Setbacks"))
for k in sorted(k for k in guides if k[0] == "SV_Setbacks" and k not in lines):  # (none left)
    g, at = guides[k]
    r = vec2.refine_polyline(sc, g, thr=14.0, halfw=18, maxgap=70, merge=True)
    lines[k] = {"pts": r["points"], "attrs": at, "how": "ridge thr=14"}

# ---- 1a. Lexington sidewalk north edge: the drawn line starts with a short steeper stub at the catch basin, then runs long
_r = match.refine(sc, [(2268.3, 1042.7), (2410.0, 1056.7), (4035.0, 1110.0)], closed=False, thr=90.0, ang_tol=5.0, dist_tol=10.0)
print("sidewalk north edge rebuilt with ids", _r["ids"], _r["flags"])
lines[("SV_Concrete", 32)] = {"pts": _r["points"], "attrs": guides[("SV_Concrete", 32)][1], "how": "atlas (2-segment)"}

# ---- 1b. east setback: vertical offset of the nearly-vertical boundary leg, then tilted offset of the S04-23-14 W leg
_sb2 = pickle.load(open(sp + r"\sb2.pkl", "rb"))["rows"]
_ya, _xa = _sb2[:, 0], _sb2[:, 1]
xA = float(np.median(_xa[_ya <= 2540]))
m = _ya >= 2600
for _ in range(6):
    b_, a_ = np.polyfit(_ya[m], _xa[m], 1)
    res = np.abs(np.polyval([b_, a_], _ya) - _xa)
    m = (_ya >= 2600) & (res <= max(2.5, 2.0 * np.median(res[_ya >= 2600])))
yk = (xA - a_) / b_                                   # kink: vertical line meets the tilted one
old = np.array(lines[("SV_Setbacks", 10)]["pts"])
p1 = old[1]; p2old = old[2]
u = (p2old - p1) / np.hypot(*(p2old - p1))            # direction of the notch's horizontal segment
t = (xA - p1[0]) / u[0]; p2 = p1 + u * t              # notch corner on the vertical line x = xA
p4y = old[-1][1]
lines[("SV_Setbacks", 10)]["pts"] = [tuple(old[0]), tuple(p1), tuple(p2), (xA, float(yk)), (float(a_ + b_ * p4y), float(p4y))]
lines[("SV_Setbacks", 10)]["how"] = "faint atlas thr=14 (+piecewise east)"
print("east setback: vertical x=%.1f to y=%.0f, then slope %.4f (%.2f deg)" % (xA, yk, b_, np.degrees(np.arctan(b_))))

# ---- 2. junctions: snap free ends to the line they should meet (extend or trim)
targets = []   # (owner key, a, b)  native px segments
for k, v in lines.items():
    P = v["pts"]
    for i in range(len(P) - 1):
        targets.append((k, np.array(P[i]), np.array(P[i + 1])))
for lay in ("SV_Parcel", "SV_BoundaryCalls"):
    for f in read_layer(lay):
        for part in f["parts"]:
            P = part
            for i in range(len(P) - 1):
                targets.append(((lay, f["oid"]), np.array(P[i]), np.array(P[i + 1])))
for f in read_layer("SV_Roads"):
    if "boundary call" in str(f["attrs"].get("kind")):
        P = f["parts"][0]; targets.append((("SV_Roads", f["oid"]), np.array(P[0]), np.array(P[-1])))


def seg_inter(E, u, a, b, ext=10.0):
    v = b - a; L = np.hypot(*v)
    if L < 1: return None
    v = v / L
    cr = u[0] * v[1] - u[1] * v[0]
    if abs(cr) < 0.34:             # < ~20 deg: not a junction
        return None
    t = ((a[0] - E[0]) * v[1] - (a[1] - E[1]) * v[0]) / cr      # along u from E
    s = np.dot(E + u * t - a, v)                                 # along target
    if s < -ext or s > L + ext:
        return None
    return E + u * t, t

ALLOW = {"SV_Concrete": {"SV_Concrete"}, "SV_Asphalt": {"SV_Concrete", "SV_Asphalt"},
         "SV_Utilities": {"SV_Roads", "SV_Asphalt", "SV_Concrete", "SV_BoundaryCalls", "SV_Parcel"},
         "SV_Adjoiners": {"SV_Parcel", "SV_BoundaryCalls", "SV_Adjoiners", "SV_Roads"},
         "SV_Setbacks": {"SV_Setbacks"}, "SV_Roads": {"SV_Parcel", "SV_BoundaryCalls", "SV_Adjoiners", "SV_Roads"}}
TOL = 20.0
log = []
for k, v in lines.items():
    P = [np.array(p) for p in v["pts"]]
    if how := v["how"]:
        pass
    if len(P) < 2 or np.hypot(*(P[0] - P[-1])) < 3:
        continue                                           # closed ring
    for end in (0, -1):
        E = P[end]; nb = P[1] if end == 0 else P[-2]
        u = (E - nb); u = u / np.hypot(*u)
        best = None
        for ok, a, b in targets:
            if ok == k or ok[0] not in ALLOW.get(k[0], ()):
                continue
            r = seg_inter(E, u, a, b)
            if r is None: continue
            X, t = r
            if abs(t) <= TOL and (best is None or abs(t) < abs(best[1])):
                best = (X, t, ok)
        if best is not None and abs(best[1]) > 0.6:
            log.append((k, "start" if end == 0 else "end", best[1] * S, best[2]))
            P[end] = best[0]
    v["pts"] = [tuple(map(float, p)) for p in P]
print("\njunction snaps (ft; + = extended, - = trimmed):")
for k, w, d, ok in log:
    print("  %-14s #%-3d %-5s %+5.2f ft -> %s #%s" % (k[0], k[1], w, d, ok[0], ok[1]))
print("%d line ends snapped" % len(log))

# ---- 2b. remove lines running on top of each other (trim the traced one; exact COGO lines always win)
from shapely.ops import substring
cogo_lines = []
for f in read_layer("SV_Roads"):
    if "boundary call" in str(f["attrs"].get("kind")):
        cogo_lines.append(LineString(f["parts"][0]))
for f in read_layer("SV_BoundaryCalls"):
    cogo_lines.append(LineString(f["parts"][0]))
def trim_against(ln, other, tol=1.6, min_overlap=6.0):
    ov = ln.intersection(other.buffer(tol))
    if ov.is_empty or ov.length * S < 1.0:
        return None
    rest = ln.difference(other.buffer(tol))
    parts = [rest] if rest.geom_type == "LineString" else list(getattr(rest, "geoms", []))
    parts = [p for p in parts if p.length > 4]
    if not parts:
        return None
    return max(parts, key=lambda p: p.length)
trimmed = []
for k, v in lines.items():
    if len(v["pts"]) < 2 or np.hypot(*(np.array(v["pts"][0]) - np.array(v["pts"][-1]))) < 3:
        continue                                           # closed rings stay as they are
    ln = LineString(v["pts"])
    for c in cogo_lines:
        r = trim_against(ln, c)
        if r is not None:
            ln = r; trimmed.append((k, "COGO"))
    v["pts"] = list(ln.coords)
keys = [k for k in lines if k[0] == "SV_Concrete"]
for i in range(len(keys)):
    for j in range(i + 1, len(keys)):
        a, b = lines[keys[i]], lines[keys[j]]
        A, Bl = LineString(a["pts"]), LineString(b["pts"])
        if A.buffer(1.6).intersection(Bl).length * S > 1.0:
            # trim the open line against the other; if one is a closed ring keep the ring intact
            ringA = np.hypot(*(np.array(a["pts"][0]) - np.array(a["pts"][-1]))) < 3
            ringB = np.hypot(*(np.array(b["pts"][0]) - np.array(b["pts"][-1]))) < 3
            if ringA and ringB:
                continue
            tgt, oth, tk = (b, A, keys[j]) if ringA else (a, Bl, keys[i]) if ringB else ((a, Bl, keys[i]) if A.length <= Bl.length else (b, A, keys[j]))
            r = trim_against(LineString(tgt["pts"]), oth)
            if r is not None:
                tgt["pts"] = list(r.coords); trimmed.append((tk, "overlap"))
print("trimmed overlaps:", trimmed)

# ---- 3. centred metric for every line
print("\ncentred on ink (px; 1px = 0.133 ft):")
bad = []
for k, v in lines.items():
    thr = 14.0 if "thr=14" in v["how"] else (20.0 if "thr=20" in v["how"] else 90.0)
    c = centered(sc, v["pts"], thr=thr, halfw=8)
    kind = str(v["attrs"].get("kind"))[:28]
    flag = "" if c["p90"] <= 2.2 else "  <-- check"
    if flag: bad.append(k)
    print("  %-13s #%-3d %-28s med %.2f p90 %.2f  ink@%3.0f%%  [%s]%s" % (k[0], k[1], kind, c["med"], c["p90"], 100 * c["frac"], v["how"], flag))
pickle.dump({"lines": lines}, open(sp + r"\final_lines.pkl", "wb"))
print("\nneed a look:", bad)
