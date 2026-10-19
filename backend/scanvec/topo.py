"""scanvec.topo - edit the pixel graph: prune spurs/hatch ticks, merge degree-2 nodes, classify components."""
import math
import numpy as np


class Topo:
    """Mutable graph. chains: id -> dict(a, b, pts Nx2 float array of (x,y) from a to b, kind)"""

    def __init__(self, pg, width_at=None):
        self.nodes = {n["id"]: {"xy": n["xy"], "kind": n["kind"]} for n in pg.nodes}
        self.chains = {}
        for e in pg.edges:
            pts = np.array([(x + .5, y + .5) for (y, x) in e["pix"]], float)
            # an edge that starts/ends inside a node cluster begins at the cluster pixel: replace by node centre
            self.chains[e["id"]] = {"a": e["a"], "b": e["b"], "pts": pts, "kind": "edge"}
        self.next_id = len(pg.edges)
        self.removed = {}           # id -> reason
        self.width_at = width_at    # callable (x,y)->stroke width px, or None
        self._adj()

    def _adj(self):
        self.adj = {n: [] for n in self.nodes}
        for cid, c in self.chains.items():
            if c["a"] in self.adj:
                self.adj[c["a"]].append(cid)
            if c["b"] in self.adj and c["b"] != c["a"]:
                self.adj[c["b"]].append(cid)
            if c["a"] == c["b"] and c["a"] in self.adj:
                self.adj[c["a"]].append(cid)   # loop counts twice for degree purposes

    def degree(self, n):
        return len(self.adj.get(n, []))

    @staticmethod
    def length(c):
        p = c["pts"]
        return float(np.sum(np.hypot(*np.diff(p, axis=0).T))) if len(p) > 1 else 0.0

    def _other(self, cid, n):
        c = self.chains[cid]
        return c["b"] if c["a"] == n else c["a"]

    def remove_chain(self, cid, reason):
        c = self.chains.pop(cid)
        self.removed[cid] = {"reason": reason, "pts": c["pts"], "a": c["a"], "b": c["b"]}
        for n in (c["a"], c["b"]):
            if n in self.adj and cid in self.adj[n]:
                self.adj[n] = [x for x in self.adj[n] if x != cid]

    def merge_degree2(self):
        """junction nodes left with exactly two chains: concatenate them into one chain"""
        changed = True
        while changed:
            changed = False
            for n in list(self.nodes):
                if n not in self.adj or self.degree(n) != 2 or self.nodes[n]["kind"] == "end":
                    continue
                c1, c2 = self.adj[n]
                if c1 == c2:
                    continue
                A, B = self.chains[c1], self.chains[c2]
                p1 = A["pts"] if A["b"] == n else A["pts"][::-1]
                a1 = A["a"] if A["b"] == n else A["b"]
                p2 = B["pts"] if B["a"] == n else B["pts"][::-1]
                b2 = B["b"] if B["a"] == n else B["a"]
                pts = np.vstack([p1, p2[1:]])
                nid = self.next_id
                self.next_id += 1
                for c in (c1, c2):
                    self.chains.pop(c)
                    for m in (A["a"], A["b"], B["a"], B["b"]):
                        if m in self.adj:
                            self.adj[m] = [x for x in self.adj[m] if x not in (c1, c2)]
                self.chains[nid] = {"a": a1, "b": b2, "pts": pts, "kind": "edge"}
                if a1 in self.adj:
                    self.adj[a1].append(nid)
                if b2 in self.adj and b2 != a1:
                    self.adj[b2].append(nid)
                elif b2 == a1:
                    self.adj[a1].append(nid)
                del self.adj[n]
                del self.nodes[n]
                changed = True
                break

    def end_direction(self, cid, n, span=25):
        """unit vector pointing AWAY from the chain at node n (outward), from the chord of the first `span` px
        (skipping the 2 pixels nearest the node, which sit inside the junction blob)"""
        c = self.chains[cid]
        p = c["pts"] if c["a"] == n else c["pts"][::-1]
        k = min(len(p) - 1, span)
        i = min(2, max(0, k - 3))
        v = p[i] - p[k]
        L = np.hypot(*v)
        return v / L if L > 0 else np.array([1.0, 0.0])

    def prune_spurs(self, spur_len=None, tick_len=80.0, perp_tol=75.0, scale=1.0):
        """terminal chains attached to a junction that are short: spur or hatch tick (roughly perpendicular to the through line).
        Iterates because removing a tick merges the wall and can expose the next spur."""
        removed = 0
        for _ in range(6):
            any_removed = False
            for cid in list(self.chains):
                if cid not in self.chains:
                    continue
                c = self.chains[cid]
                a, b = c["a"], c["b"]
                if a == b:
                    continue
                da, db = self.degree(a), self.degree(b)
                if (da == 1) == (db == 1):
                    continue                            # not terminal (or isolated both-end chain)
                free, att = (a, b) if da == 1 else (b, a)
                L = self.length(c)
                w = self.width_at(*self.nodes[att]["xy"]) if self.width_at else 5.0
                sl = spur_len if spur_len is not None else max(12.0 * scale, 2.5 * w)
                if self.degree(att) < 3:
                    continue
                kind = None
                if L <= sl:
                    kind = "spur"
                elif L <= tick_len * scale:
                    # tick = roughly perpendicular to the other (through) chains at the attachment node
                    others = [x for x in self.adj[att] if x != cid]
                    if len(others) == 2:
                        d0 = self.end_direction(cid, att)
                        d1 = self.end_direction(others[0], att)
                        d2 = self.end_direction(others[1], att)
                        through_axis = d1 - d2
                        nrm = np.hypot(*through_axis)
                        if nrm > 0.5:                   # others are on opposite sides
                            ang = abs(math.degrees(math.acos(max(-1, min(1, abs(float(d0 @ (through_axis / nrm))))))))
                            if 90 - ang <= perp_tol:
                                kind = "hatch tick"
                if kind:
                    self.remove_chain(cid, kind)
                    if free in self.nodes and not self.adj.get(free):
                        del self.adj[free]
                        del self.nodes[free]
                    removed += 1
                    any_removed = True
            self.merge_degree2()
            if not any_removed:
                break
        return removed

    def components(self):
        """connected components of the remaining chains: id -> dict(chains, length, bbox)"""
        parent = {}

        def find(x):
            while parent.setdefault(x, x) != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x
        for cid, c in self.chains.items():
            ra, rb = find(("n", c["a"])), find(("n", c["b"]))
            if ra != rb:
                parent[ra] = rb
        comps = {}
        for cid, c in self.chains.items():
            r = find(("n", c["a"]))
            comps.setdefault(r, []).append(cid)
        out = []
        for r, cids in comps.items():
            pts = np.vstack([self.chains[c]["pts"] for c in cids])
            out.append({"chains": cids, "length": sum(self.length(self.chains[c]) for c in cids),
                        "bbox": (float(pts[:, 0].min()), float(pts[:, 1].min()), float(pts[:, 0].max()), float(pts[:, 1].max()))})
        return out
