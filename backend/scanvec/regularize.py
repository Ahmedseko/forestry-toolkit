"""scanvec.regularize - exact orthogonality / parallelism on shared vertices (equality-constrained least squares)."""
import math
import numpy as np


def dominant_axis(edges_xy, min_len=8.0):
    """length-weighted dominant orientation modulo 90 degrees (doubled-angle on the 4-fold circle). Returns degrees in [0,90)."""
    s = c = 0.0
    for a, b in edges_xy:
        d = b - a
        L = float(np.hypot(*d))
        if L < min_len:
            continue
        t = math.atan2(d[1], d[0]) * 4.0
        s += L * math.sin(t)
        c += L * math.cos(t)
    if s == 0 and c == 0:
        return 0.0
    return (math.degrees(math.atan2(s, c)) / 4.0) % 90.0


def _regularize_cluster(model, face_ids, tol_deg=4.5, min_edge=8.0, max_move=3.0, axis_deg=None):
    """Make every edge of the given faces that is within tol_deg of the dominant axis (or its perpendicular) exactly
    axis-aligned, moving shared vertices as little as possible. Returns dict(report)."""
    vids = set()
    edges = []
    for fid in face_ids:
        f = model.faces[fid]
        for ring in [f["ring"]] + list(f["holes"]):
            for a, b in zip(ring, ring[1:] + ring[:1]):
                if a != b:
                    edges.append((a, b))
                    vids.update((a, b))
    edges = list({(min(a, b), max(a, b)) for a, b in edges})
    vlist = sorted(vids)
    index = {v: i for i, v in enumerate(vlist)}
    q0 = model.V[vlist].copy()
    if axis_deg is None:
        axis_deg = dominant_axis([(model.V[a], model.V[b]) for a, b in edges], min_edge)
    ax = np.array([math.cos(math.radians(axis_deg)), math.sin(math.radians(axis_deg))])
    ay = np.array([-ax[1], ax[0]])
    rows = []
    n_con = 0
    for a, b in edges:
        d = model.V[b] - model.V[a]
        L = float(np.hypot(*d))
        if L < min_edge:
            continue
        ang = math.degrees(math.atan2(d @ ay, d @ ax)) % 180.0     # angle relative to the axis frame
        dev = min(abs(ang), abs(ang - 90.0), abs(ang - 180.0))
        if dev > tol_deg:
            continue
        # edge should be parallel to ax (ang~0/180) -> d.ay = 0 ; or to ay (ang~90) -> d.ax = 0
        n = ay if (abs(ang) <= tol_deg or abs(ang - 180.0) <= tol_deg) else ax
        row = np.zeros(2 * len(vlist))
        ia, ib = index[a], index[b]
        row[2 * ia:2 * ia + 2] = -n
        row[2 * ib:2 * ib + 2] = n
        rows.append(row)
        n_con += 1
    if not rows:
        return {"axis_deg": round(axis_deg, 3), "constraints": 0, "max_move_px": 0.0, "moved_vertices": 0}
    A = np.array(rows)
    x0 = q0.ravel()
    # minimise |x - x0|^2  s.t.  A x = 0   ->   x = x0 - A^T (A A^T)^+ A x0
    lam = np.linalg.lstsq(A @ A.T, A @ x0, rcond=None)[0]
    x = x0 - A.T @ lam
    q1 = x.reshape(-1, 2)
    move = np.hypot(*(q1 - q0).T)
    report = {"axis_deg": round(axis_deg, 3), "constraints": n_con, "max_move_px": round(float(move.max()), 3),
              "mean_move_px": round(float(move.mean()), 3), "moved_vertices": int((move > 1e-6).sum())}
    if move.max() > max_move:
        report["applied"] = False
        report["reason"] = "movement %.2f px exceeds limit %.2f px - not applied" % (move.max(), max_move)
        return report
    model.V[vlist] = q1
    model.rev += 1
    report["applied"] = True
    return report


def clusters(model, face_ids):
    """faces connected through shared vertices (two or more) form one rigid-orientation cluster (a house with its porch/steps)"""
    face_ids = list(face_ids)
    parent = {f: f for f in face_ids}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    owner = {}
    shared = {}
    for f in face_ids:
        for v in set(model.faces[f]["ring"]):
            shared.setdefault(v, []).append(f)
    count = {}
    for v, fs in shared.items():
        for i in range(len(fs)):
            for j in range(i + 1, len(fs)):
                k = (min(fs[i], fs[j]), max(fs[i], fs[j]))
                count[k] = count.get(k, 0) + 1
    for (a, b), n in count.items():
        if n >= 2:
            parent[find(a)] = find(b)
    out = {}
    for f in face_ids:
        out.setdefault(find(f), []).append(f)
    return list(out.values())


def regularize_faces(model, face_ids, tol_deg=4.5, min_edge=8.0, max_move=3.0, axis_deg=None):
    """regularize each rigid cluster (house + attachments) with its own dominant axis"""
    reports = []
    for cl in clusters(model, face_ids):
        r = _regularize_cluster(model, cl, tol_deg, min_edge, max_move, axis_deg)
        r["faces"] = sorted(cl)
        reports.append(r)
    moved = [r.get("max_move_px", 0.0) for r in reports]
    return {"clusters": reports, "applied": sum(1 for r in reports if r.get("applied")), "not_applied": sum(1 for r in reports if r.get("applied") is False),
            "max_move_px": max(moved) if moved else 0.0}
