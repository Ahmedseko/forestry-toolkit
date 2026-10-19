"""scanvec.session - pipeline + persistent state for one scanned sheet."""
import os
import re
import sys
import time
import pickle
import numpy as np
from scipy import ndimage as ndi

from . import core, topo, fit, geom, dashes
from .model import Model

ROOT = os.path.join(os.environ.get("LOCALAPPDATA", ""), "LandTreeAnalyzer", "scan")


def session_dir(key):
    d = os.path.join(ROOT, key)
    os.makedirs(d, exist_ok=True)
    return d


def make_key(pdf, page):
    base = re.sub(r"[^A-Za-z0-9]+", "_", os.path.splitext(os.path.basename(pdf))[0]).strip("_")
    return "%s_p%d" % (base, page)


class State:
    """gray (memory-mapped), skeleton, chains (vertex arrays), model, calibration"""

    def __init__(self, key):
        self.key = key
        self.dir = session_dir(key)
        self.info = {}
        self.chains = {}
        self.model = None
        self.calib = None
        self.points = []
        self.overlay = set()
        self.chain_style = {}
        self.next_chain = 10_000_000
        self.sheet = None
        self._gray = None

    # ---- files
    @property
    def gray(self):
        if self._gray is None:
            self._gray = np.load(os.path.join(self.dir, "gray.npy"), mmap_mode="r")
        return self._gray

    def get_sheet(self):
        if self.sheet is None:
            self.sheet = fit.Sheet(np.asarray(self.gray))
        return self.sheet

    def skeleton(self):
        p = os.path.join(self.dir, "skeleton.npz")
        return np.load(p)["sk"]

    def save(self):
        with open(os.path.join(self.dir, "state.pkl"), "wb") as f:
            pickle.dump({"info": self.info, "chains": self.chains, "model": self.model, "calib": self.calib,
                         "points": self.points, "overlay": self.overlay, "chain_style": self.chain_style, "next_chain": self.next_chain}, f)

    @classmethod
    def load(cls, key):
        s = cls(key)
        p = os.path.join(s.dir, "state.pkl")
        if not os.path.exists(p):
            raise FileNotFoundError("session %r not prepared yet - run scan_prepare first" % key)
        with open(p, "rb") as f:
            d = pickle.load(f)
        s.info, s.chains, s.model, s.calib, s.next_chain = d["info"], d["chains"], d["model"], d["calib"], d["next_chain"]
        s.points = d.get("points", [])
        s.overlay = d.get("overlay", set())
        s.chain_style = d.get("chain_style", {})
        return s


def prepare(pdf, page=1, dpi=300, comp_min_len=250.0, log=None, faint=True):
    t0 = time.time()
    log = log or (lambda *a: None)
    key = make_key(pdf, page)
    st = State(key)
    gray, info = core.load_native_gray(pdf, page, dpi)
    np.save(os.path.join(st.dir, "gray.npy"), gray)
    log("loaded %s %dx%d" % (info["source"], info["width"], info["height"]))
    ink, thr = core.ink_mask(gray)
    ink = core.clean_ink(ink)
    sk = core.skeleton(ink)
    np.savez_compressed(os.path.join(st.dir, "skeleton.npz"), sk=sk)
    edt = ndi.distance_transform_edt(ink).astype(np.float32)
    H, W = gray.shape

    def width_at(x, y):
        return float(2 * edt[int(min(max(y, 0), H - 1)), int(min(max(x, 0), W - 1))])
    log("ink thr %.0f, skeleton %d px (%.0fs)" % (thr, int(sk.sum()), time.time() - t0))
    pg = core.PixelGraph(sk)
    log("pixel graph %s (%.0fs)" % (pg.summary(), time.time() - t0))
    scale = max(0.5, float(info.get('native_dpi', 300.0)) / 300.0)     # pixel thresholds are tuned for 300 dpi
    comp_min_len = comp_min_len * scale
    T = topo.Topo(pg, width_at)
    pruned = T.prune_spurs(scale=scale)
    log("pruned %d spurs/ticks (%.0fs)" % (pruned, time.time() - t0))
    sheet = fit.Sheet(gray)
    R = geom.build_geometry(sheet, T, comp_min_len=comp_min_len)
    log("fitted %d chains (%.0fs)" % (len(R["chains"]), time.time() - t0))
    st.chains = {int(k): np.asarray(v) for k, v in R["chains"].items()}
    # dashed / dash-dot lines among the short components -> one logical edge per run (overlay: never splits faces)
    small = [c for c in T.components() if c["length"] < comp_min_len]
    runs = dashes.find_dashed_runs(T, small, min_span=90.0 * scale)
    for r in runs:
        cid = st.next_chain
        st.next_chain += 1
        st.chains[cid] = dashes.run_to_chain(sheet, r)
        st.overlay.add(cid)
        st.chain_style[cid] = "dashed"
    log("dashed runs: %d (%.0fs)" % (len(runs), time.time() - t0))
    if faint:
        add_faint(st, gray, ink, sheet, comp_min_len, log)
        log("faint lines done (%.0fs)" % (time.time() - t0))
    st.model = Model.from_chains(st.chains, overlay=st.overlay)
    st.info = dict(info, ink_threshold=thr, skeleton_px=int(sk.sum()), spurs_removed=int(pruned),
                   graph=pg.summary(), prepared_seconds=round(time.time() - t0, 1), pdf=pdf, page=page)
    st.save()
    return st


def add_faint(st, gray, ink, sheet, comp_min_len, log):
    """grey / very light lines (setbacks, hidden lines): lower ink threshold away from strong ink; solid runs and dashed runs become overlay chains"""
    from scipy import ndimage as ndi
    d = ndi.gaussian_filter(255.0 - gray.astype(np.float32), 1.0)
    near_ink = ndi.binary_dilation(ink, iterations=6)
    faint = (d > 14) & ~near_ink
    faint = core.clean_ink(faint, min_area=40)
    if faint.sum() < 200:
        return
    sk = core.skeleton(faint)
    pg = core.PixelGraph(sk)
    T = topo.Topo(pg, None)
    T.prune_spurs(spur_len=10.0)
    fs = fit.Sheet(gray)
    comps = T.components()
    big = [c for c in comps if c["length"] >= 120]
    chains = {}
    for c in big:
        for cid in c["chains"]:
            pcs = geom.fit_chain(fs, T.chains[cid], thr=12.0)
            v = [T.chains[cid]["pts"][0]]
            for k in range(len(pcs) - 1):
                f1, f2 = pcs[k]["f"], pcs[k + 1]["f"]
                x = fit.intersect_lines(f1, f2) if (f1 is not None and f2 is not None) else None
                v.append(x if x is not None and np.hypot(*(x - pcs[k]["q"])) < 8 else pcs[k]["q"])
            v.append(T.chains[cid]["pts"][-1])
            chains[cid] = np.array(v)
    n_solid = 0
    for cid, v in chains.items():
        if len(v) >= 2 and np.sum(np.hypot(*np.diff(v, axis=0).T)) >= 60:
            k = st.next_chain
            st.next_chain += 1
            st.chains[k] = v
            st.overlay.add(k)
            st.chain_style[k] = "faint"
            n_solid += 1
    small = [c for c in comps if c["length"] < 120]
    runs = dashes.find_dashed_runs(T, small, min_span=100.0)
    for r in runs:
        k = st.next_chain
        st.next_chain += 1
        st.chains[k] = dashes.run_to_chain(fs, r, thr=12.0)
        st.overlay.add(k)
        st.chain_style[k] = "faint dashed"
    log("faint: %d solid chains, %d dashed runs" % (n_solid, len(runs)))


def rebuild(st):
    """recompute the subdivision from st.chains, keeping labels"""
    prev = st.model
    st.model = Model.from_chains(st.chains, prev=prev, overlay=st.overlay)
    return st.model
