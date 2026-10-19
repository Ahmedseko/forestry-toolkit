"""scanvec.core - native-resolution ink -> skeleton -> pixel graph (nodes + edge chains).

Everything is in NATIVE image pixel coordinates, continuous convention: the centre of pixel (col,row) is (col+.5,row+.5).
"""
import os, sys, math
import numpy as np
from scipy import ndimage as ndi

PYLIBS = os.path.join(os.environ.get("LOCALAPPDATA", ""), "LandTreeAnalyzer", "pylibs")
if os.path.isdir(PYLIBS):
    sys.path.insert(0, PYLIBS)


def load_native_gray(pdf, page=1, dpi=300):
    """Largest embedded image of the page at its own resolution (no resampling); otherwise a render at `dpi`.
    Returns (gray uint8, info dict)."""
    if os.path.splitext(pdf)[1].lower() in (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp"):
        from PIL import Image
        Image.MAX_IMAGE_PIXELS = None
        img = Image.open(pdf).convert("L")
        g = np.asarray(img, dtype=np.uint8)
        return g, {"source": "image file", "native_dpi": float(img.info.get("dpi", (dpi, dpi))[0] or dpi), "width": int(g.shape[1]),
                   "height": int(g.shape[0]), "page_pt": [0, 0]}
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(pdf)
    pg = doc[page - 1]
    w_pt, h_pt = pg.get_size()
    best = None
    try:
        for o in pg.get_objects():
            try:
                bm = o.get_bitmap()
            except Exception:
                continue
            if best is None or bm.width * bm.height > best.width * best.height:
                best = bm
    except Exception:
        best = None
    full = (w_pt / 72.0 * dpi) * (h_pt / 72.0 * dpi)
    if best is not None and best.width * best.height >= 0.25 * full:
        img = best.to_pil().convert("L")
        info = {"source": "embedded image", "native_dpi": round(img.width / (w_pt / 72.0), 1)}
    else:
        img = pg.render(scale=dpi / 72.0).to_pil().convert("L")
        info = {"source": "rendered", "native_dpi": float(dpi)}
    g = np.asarray(img, dtype=np.uint8)
    info.update({"width": int(g.shape[1]), "height": int(g.shape[0]), "page_pt": [round(w_pt, 1), round(h_pt, 1)]})
    return g, info


def ink_mask(gray, thr=None, hysteresis=25.0):
    """Ink mask. thr: Otsu on the page clipped to a sane band (dark ink on light paper). With hysteresis > 0, pixels up to
    `hysteresis` grey levels lighter than thr count as ink when they are connected to confident ink - this recovers thin or
    faded continuations of strokes (photocopies) without turning paper noise into lines."""
    if thr is None:
        from skimage.filters import threshold_otsu
        thr = float(np.clip(threshold_otsu(gray[::4, ::4]), 110, 175))
    strong = gray < thr
    if hysteresis and hysteresis > 0:
        from skimage.filters import apply_hysteresis_threshold
        d = 255.0 - gray.astype(np.float32)
        return apply_hysteresis_threshold(d, 255.0 - (thr + hysteresis), 255.0 - thr), thr
    return strong, thr


def clean_ink(ink, min_area=6):
    lab, n = ndi.label(ink, structure=np.ones((3, 3)))
    if n == 0:
        return ink
    sizes = ndi.sum(ink, lab, range(1, n + 1))
    keep = np.zeros(n + 1, bool)
    keep[1:] = sizes >= min_area
    return keep[lab]


def skeleton(ink):
    from skimage.morphology import skeletonize
    sk = skeletonize(ink)
    # drop 8-connected staircase corner pixels that create false degree-3 junctions
    # (a pixel with exactly two neighbours that are themselves 8-adjacent is redundant)
    k = np.ones((3, 3), np.int16)
    k[1, 1] = 0
    for _ in range(2):
        deg = ndi.convolve(sk.astype(np.int16), k, mode="constant")
        cand = sk & (deg == 2)
        ys, xs = np.nonzero(cand)
        for y, x in zip(ys, xs):
            if not sk[y, x] or y < 1 or x < 1 or y >= sk.shape[0] - 1 or x >= sk.shape[1] - 1:
                continue
            nb = [(y + dy, x + dx) for dy in (-1, 0, 1) for dx in (-1, 0, 1) if (dy or dx) and sk[y + dy, x + dx]]
            if len(nb) == 2 and max(abs(nb[0][0] - nb[1][0]), abs(nb[0][1] - nb[1][1])) == 1:
                sk[y, x] = False
    return sk


NB8 = [(-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1)]


class PixelGraph:
    """nodes: list of dict(id, xy, kind end|junction|cycle, pix [(y,x)...])
       edges: list of dict(id, a, b, pix [(y,x)... from node a to node b], length)"""

    def __init__(self, sk):
        self.sk = sk
        self.h, self.w = sk.shape
        self._build()

    def _build(self):
        sk = self.sk
        k = np.ones((3, 3), np.int16)
        k[1, 1] = 0
        deg = ndi.convolve(sk.astype(np.int16), k, mode="constant") * sk
        self.deg = deg
        is_node = sk & ((deg == 1) | (deg >= 3))
        lab, n = ndi.label(is_node, structure=np.ones((3, 3)))
        objs = ndi.find_objects(lab)
        self.nodes = []
        node_of = np.full(sk.shape, -1, np.int32)
        for i in range(n):
            sl = objs[i]
            ys, xs = np.nonzero(lab[sl] == i + 1)
            ys = ys + sl[0].start
            xs = xs + sl[1].start
            kind = "end" if (len(ys) == 1 and deg[ys[0], xs[0]] == 1) else "junction"
            nid = len(self.nodes)
            self.nodes.append({"id": nid, "xy": (float(xs.mean() + .5), float(ys.mean() + .5)), "kind": kind,
                               "pix": list(zip(ys.tolist(), xs.tolist()))})
            node_of[ys, xs] = nid
        self.node_of = node_of
        used = np.zeros(sk.shape, bool)
        self.edges = []
        H, W = sk.shape

        def neighbours(y, x):
            for dy, dx in NB8:
                yy, xx = y + dy, x + dx
                if 0 <= yy < H and 0 <= xx < W and sk[yy, xx]:
                    yield yy, xx

        for nd in self.nodes:
            for (y0, x0) in nd["pix"]:
                for (y1, x1) in neighbours(y0, x0):
                    if node_of[y1, x1] == nd["id"] or used[y1, x1]:
                        continue
                    path = [(y0, x0), (y1, x1)]
                    used[y1, x1] = True
                    cur = (y1, x1)
                    prev = (y0, x0)
                    end_node = node_of[y1, x1]
                    while end_node < 0:
                        nxt = None
                        for (yy, xx) in neighbours(*cur):
                            if (yy, xx) == prev or (used[yy, xx] and node_of[yy, xx] < 0):
                                continue
                            nxt = (yy, xx)
                            if node_of[yy, xx] >= 0:
                                break
                        if nxt is None:
                            break
                        path.append(nxt)
                        if node_of[nxt] >= 0:
                            end_node = node_of[nxt]
                            break
                        used[nxt] = True
                        prev, cur = cur, nxt
                    self.edges.append({"id": len(self.edges), "a": nd["id"], "b": int(end_node) if end_node >= 0 else -1, "pix": path})
        # isolated cycles (no node at all)
        rest = sk & ~used & (node_of < 0)
        lab2, n2 = ndi.label(rest, structure=np.ones((3, 3)))
        for i in range(1, n2 + 1):
            ys, xs = np.nonzero(lab2 == i)
            if len(ys) < 12:
                continue
            start = (int(ys[0]), int(xs[0]))
            nid = len(self.nodes)
            self.nodes.append({"id": nid, "xy": (start[1] + .5, start[0] + .5), "kind": "cycle", "pix": [start]})
            path = [start]
            prev = None
            cur = start
            seen = {start}
            while True:
                nxt = None
                for (yy, xx) in neighbours(*cur):
                    if (yy, xx) != prev and (yy, xx) not in seen:
                        nxt = (yy, xx)
                        break
                if nxt is None:
                    break
                path.append(nxt)
                seen.add(nxt)
                prev, cur = cur, nxt
            path.append(start)
            self.edges.append({"id": len(self.edges), "a": nid, "b": nid, "pix": path})
        for e in self.edges:
            p = np.array(e["pix"], float)
            e["length"] = float(np.sum(np.hypot(*np.diff(p, axis=0).T))) if len(p) > 1 else 0.0

    def summary(self):
        return {"nodes": len(self.nodes), "ends": sum(n["kind"] == "end" for n in self.nodes),
                "junctions": sum(n["kind"] == "junction" for n in self.nodes), "edges": len(self.edges)}
