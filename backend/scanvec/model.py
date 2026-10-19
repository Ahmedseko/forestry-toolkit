"""scanvec.model - the persistent planar subdivision: shared vertex table, segments, faces, labels.

All coordinates are native image pixels. Faces and segments refer to vertex ids, so editing a vertex moves every
incident face identically (no gaps / overlaps by construction)."""
import numpy as np
import shapely
from shapely.geometry import LineString, Polygon
from shapely.strtree import STRtree

KEY = 1e4          # vertex identity grid: 1e-4 px


def _k(p):
    return (int(round(p[0] * KEY)), int(round(p[1] * KEY)))


class Model:
    def __init__(self):
        self.V = np.zeros((0, 2))            # vertex table
        self.segs = []                       # (v0, v1, chain_id)
        self.faces = {}                      # face id -> dict(ring [vertex ids], holes [[vertex ids]], area)
        self.labels = {}                     # face id -> dict(layer, attrs, group)
        self.edge_labels = {}                # chain id -> dict(layer, attrs)
        self.rev = 0
        self.chain_of_seg = {}
        self.dangles = []
        self.overlay = set()

    # ------------------------------------------------------------------ build
    @classmethod
    def from_chains(cls, chains, min_area=20.0, prev=None, overlay=()):
        """chains: id -> Nx2 vertex arrays. Builds noded segments + faces with stable-ish ids."""
        m = cls()
        overlay = set(overlay)
        m.overlay = overlay
        lines, owners = [], []
        for cid, v in chains.items():
            if cid in overlay:
                continue
            v = np.asarray(v, float)
            keep = [0] + [i for i in range(1, len(v)) if np.hypot(*(v[i] - v[i - 1])) > 1e-6]
            v = v[keep]
            if len(v) >= 2:
                lines.append(LineString(v))
                owners.append(cid)
        ml = shapely.MultiLineString(lines)
        noded = shapely.node(ml)
        parts = list(shapely.get_parts(noded))
        vid = {}
        V = []

        def vertex(p):
            kk = _k(p)
            if kk not in vid:
                vid[kk] = len(V)
                V.append((kk[0] / KEY, kk[1] / KEY))
            return vid[kk]
        tree = STRtree(lines)
        for g in parts:
            c = np.array(g.coords)
            mid = shapely.Point(*c[len(c) // 2]) if len(c) > 2 else shapely.Point(*((c[0] + c[1]) / 2))
            cand = tree.query(mid.buffer(0.6))
            owner = owners[int(cand[int(np.argmin([lines[i].distance(mid) for i in cand]))])] if len(cand) else -1
            for a, b in zip(c[:-1], c[1:]):
                va, vb = vertex(a), vertex(b)
                if va != vb:
                    m.segs.append((va, vb, owner))
        polys, cuts, dangles, invalid = shapely.polygonize_full(parts)
        fl = [p for p in shapely.get_parts(polys) if p.area >= min_area]
        fl.sort(key=lambda p: (round(p.centroid.y / 40), p.centroid.x))
        for i, p in enumerate(fl, 1):
            m.faces[i] = {"ring": [vertex(c) for c in p.exterior.coords[:-1]],
                          "holes": [[vertex(c) for c in r.coords[:-1]] for r in p.interiors], "area": p.area}
        # overlay chains (dashed / faint lines): kept as plain segments, never noded into the face subdivision
        for cid in overlay:
            if cid not in chains:
                continue
            v = np.asarray(chains[cid], float)
            for a, b in zip(v[:-1], v[1:]):
                va, vb = vertex(a), vertex(b)
                if va != vb:
                    m.segs.append((va, vb, cid))
        m.V = np.array(V)
        m.dangles = [np.array(d.coords) for d in shapely.get_parts(dangles)]
        m.rev = 1
        if prev is not None:
            m._inherit(prev)
        return m

    def _inherit(self, prev):
        """carry labels across a rebuild: match faces by overlap"""
        old = {i: prev.polygon(i) for i in prev.labels}
        if not old:
            return
        new = {i: self.polygon(i) for i in self.faces}
        tree = STRtree(list(new.values()))
        keys = list(new.keys())
        for oi, op in old.items():
            for j in tree.query(op):
                nf = new[keys[j]]
                inter = nf.intersection(op).area
                if inter > 0.5 * min(nf.area, op.area):
                    self.labels[keys[j]] = dict(prev.labels[oi])
        self.edge_labels = dict(prev.edge_labels)
        self.rev = prev.rev + 1

    # --------------------------------------------------------------- geometry
    def ring_xy(self, ids):
        return self.V[ids]

    def polygon(self, fid):
        f = self.faces[fid]
        return Polygon(self.V[f["ring"]], [self.V[h] for h in f["holes"]])

    def centroid(self, fid):
        c = self.polygon(fid).centroid
        return float(c.x), float(c.y)

    def neighbors(self):
        """face id -> set of face ids sharing at least one segment"""
        by_seg = {}
        for fid, f in self.faces.items():
            r = f["ring"]
            for a, b in zip(r, r[1:] + r[:1]):
                by_seg.setdefault((min(a, b), max(a, b)), set()).add(fid)
        nb = {i: set() for i in self.faces}
        for s in by_seg.values():
            for a in s:
                nb[a] |= (s - {a})
        return nb

    def segments_xy(self):
        return [(self.V[a], self.V[b], c) for a, b, c in self.segs]

    def chain_lines(self):
        by = {}
        for a, b, c in self.segs:
            by.setdefault(c, []).append((a, b))
        out = {}
        for c, ss in by.items():
            out[c] = [(self.V[a], self.V[b]) for a, b in ss]
        return out

    def group_polygon(self, fids):
        """union of faces (shared edges dissolve exactly because vertices are shared)"""
        from shapely.ops import unary_union
        u = unary_union([self.polygon(i) for i in fids])
        return u
