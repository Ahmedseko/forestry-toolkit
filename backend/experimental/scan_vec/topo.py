from common import *
import pickle
S = 0.1334
FAM = ("SV_Concrete", "SV_Roads", "SV_Asphalt", "SV_Utilities", "SV_Adjoiners", "SV_Setbacks", "SV_BoundaryCalls", "SV_Parcel")
feats = []
for lay in FAM:
    for f in read_layer(lay):
        for part in f["parts"]:
            feats.append((lay, f["oid"], f["attrs"], np.array(part)))
print("features:", len(feats))


def seg_dist(p, a, b):
    ab = b - a; L2 = float(ab @ ab)
    t = 0 if L2 == 0 else max(0, min(1, float((p - a) @ ab) / L2))
    q = a + ab * t
    return float(np.hypot(*(p - q))), q, t


rows = []
for lay, oid, at, P in feats:
    if lay in ("SV_Parcel",):
        continue
    if len(P) < 2 or np.hypot(*(P[0] - P[-1])) < 3:
        continue
    for endname, E, nb in (("start", P[0], P[1]), ("end", P[-1], P[-2])):
        best = None
        for lay2, oid2, at2, P2 in feats:
            if (lay2, oid2) == (lay, oid):
                continue
            for a, b in zip(P2[:-1], P2[1:]):
                d, q, t = seg_dist(E, a, b)
                if best is None or d < best[0]:
                    best = (d, lay2, oid2, q, a, b)
        d, lay2, oid2, q, a, b = best
        u = (E - nb) / np.hypot(*(E - nb)); v = (b - a) / np.hypot(*(b - a))
        ang = np.degrees(np.arccos(min(1, abs(float(u @ v)))))
        rows.append((lay, oid, endname, d * S, lay2, oid2, ang, E))
print("\nline ends whose nearest other line is 0.03 - 7 ft away (not touching):")
print("%-13s %-4s %-5s %7s  %-16s %-4s %6s   %s" % ("layer", "oid", "end", "gap_ft", "nearest", "oid", "angle", "kind"))
cnt = 0
kinds = {(l, o): a.get("kind") or a.get("note") or "" for l, o, a, _ in feats}
for r in sorted(rows, key=lambda r: r[3]):
    if 0.03 < r[3] < 7.0:
        cnt += 1
        print("%-13s %-4d %-5s %7.2f  %-16s %-4d %5.0f°   %s" % (r[0], r[1], r[2], r[3], r[4], r[5], r[6], str(kinds[(r[0], r[1])])[:34]))
print("count:", cnt)
pickle.dump(rows, open(sp + r"\topo.pkl", "wb"))
