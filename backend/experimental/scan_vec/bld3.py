from common import *
import bld2, pickle
from shapely.ops import unary_union
S2 = 0.1334 ** 2
sc = bld2.sc
polys, extra = bld2.polys, bld2.extra

feat = []   # (key, type, note, polygon pts)
TYPE = {1: "House", 2: "Porch", 3: "Stoop", 4: "Steps", 5: "Deck", 6: "Steps", 7: "House", 8: "Deck", 9: "Stoop", 10: "Landing", 11: "Steps", 12: "Steps"}
for oid, p in polys.items():
    pts, th, n0 = bld2.build(p, min_edge=32.0 if TYPE[oid] == "House" else 10.0)
    feat.append((oid, pts, th))
for k, p in enumerate(extra):
    pts, th, n0 = bld2.build(p)
    feat.append((100 + k, pts, th))

# priority: houses first, then big attachments, steps last; later ones lose any overlap
prio = {"House": 0, "Porch": 1, "Stoop": 1, "Landing": 1, "Deck": 1, "Steps": 2}
def typ(k):
    return TYPE.get(k, "Steps")
order = sorted(feat, key=lambda f: (prio[typ(f[0])], f[0]))
GROW = 1.0       # px: closes slivers narrower than 2 px between neighbouring shapes
placed = []
final = {}
for k, pts, th in order:
    g = Polygon(pts).buffer(GROW, join_style=2)
    for q in placed:
        g = g.difference(q)
    if g.geom_type != "Polygon":
        parts = [x for x in getattr(g, "geoms", []) if x.geom_type == "Polygon"]
        g = max(parts, key=lambda x: x.area) if parts else g
    g = g.buffer(-0.0)
    placed.append(g)
    final[k] = g

# report
print("%-4s %-7s verts  area_sqft  theta0" % ("key", "type"))
for k, pts, th in feat:
    g = final[k]
    print("%-4s %-7s %4d  %8.0f   %.2f" % (k, typ(k), len(g.exterior.coords) - 1, g.area * S2, th))
ov = 0.0; n = 0
ks = list(final)
for i in range(len(ks)):
    for j in range(i + 1, len(ks)):
        a = final[ks[i]].intersection(final[ks[j]]).area * S2
        if a > 0.01:
            ov += a; n += 1
            print("  overlap", ks[i], ks[j], "%.3f sqft" % a)
print("pairs overlapping > 0.01 sqft:", n)
pickle.dump({"final": {k: list(g.exterior.coords) for k, g in final.items()}, "types": {k: typ(k) for k in final}}, open(sp + r"\bld3.pkl", "wb"))
for name, crop in (("h1", (2300, 1500, 3050, 2250)), ("h2", (2400, 2250, 3050, 2800))):
    qa_native(sc, crop, [np.array(list(g.exterior.coords)) for g in final.values()], sp + "\\b3_%s.png" % name, zoom=1.6, w=1)
