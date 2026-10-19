from common import *
import pickle


def centered(sc, pts, halfw=8, thr=90.0, step=3.0):
    """offset (px) of the ink stroke centre from the polyline, at every station that has ink within +-halfw"""
    offs = []; n_st = 0
    P = [np.asarray(p, float) for p in pts]
    for a, b in zip(P[:-1], P[1:]):
        L = float(np.hypot(*(b - a)))
        if L < 3:
            continue
        u = (b - a) / L; n = np.array([-u[1], u[0]])
        ts = np.arange(2.0, L - 2.0, step)
        if not len(ts):
            continue
        o = np.arange(-halfw, halfw + 1e-9, 0.5)
        xy = a + ts[:, None, None] * u + o[None, :, None] * n
        prof = sc.samp(xy.reshape(-1, 2)).reshape(len(ts), len(o))
        n_st += len(ts)
        for row in prof:
            rr = nv.runs(row, thr)
            if not rr:
                continue
            r0, r1 = min(rr, key=lambda r: 0 if o[r[0]] <= 0 <= o[r[1]] else min(abs(o[r[0]]), abs(o[r[1]])))
            w = row[r0:r1 + 1]
            offs.append(float((o[r0:r1 + 1] * w).sum() / w.sum()))
    offs = np.abs(np.array(offs)) if offs else np.array([np.nan])
    return {"n": int(len(offs)), "frac": len(offs) / max(1, n_st), "med": float(np.nanmedian(offs)), "p90": float(np.nanpercentile(offs, 90)), "max": float(np.nanmax(offs))}


if __name__ == "__main__":
    sc = nv.Scan()
    d = pickle.load(open(sp + r"\rl.pkl", "rb"))
    print("%-13s %-4s %-26s %6s  %7s %7s %7s  frac-with-ink" % ("layer", "oid", "kind", "len_ft", "med_px", "p90_px", "max_px"))
    for (lay, oid), v in d.items():
        c = centered(sc, v["points"])
        L = LineString(v["points"]).length * 0.1334
        flag = "" if c["p90"] <= 1.5 else "   <-- check"
        print("%-13s %-4d %-26s %6.0f  %7.2f %7.2f %7.2f  %3.0f%%%s" % (lay, oid, str(v["attrs"].get("kind"))[:26], L, c["med"], c["p90"], c["max"], 100 * c["frac"], flag))
