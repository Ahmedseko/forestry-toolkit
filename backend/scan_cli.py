"""scan_cli.py - command line front end for scanvec (the scan_* MCP tools call this).

    python scan_cli.py --request req.json --summary out.json

req: {"cmd": "prepare|status|view|list|assign|unassign|bridges|remove_edges|add_edge|regularize|calibrate|cogo|qa|uncovered|commit|ocr", ...}
Every command except prepare/cogo works on a prepared session named by "session" (or derived from pdf_path+page)."""
import argparse
import json
import os
import subprocess
import sys
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np

from scanvec import session as S, ops, cogo


class Enc(json.JSONEncoder):
    def default(self, o):
        if isinstance(o, (np.integer,)):
            return int(o)
        if isinstance(o, (np.floating,)):
            return float(o)
        if isinstance(o, np.ndarray):
            return o.tolist()
        return super().default(o)


def key_of(r):
    return r.get("session") or S.make_key(r["pdf_path"], int(r.get("page", 1)))


def progress_path(key):
    return os.path.join(S.session_dir(key), "progress.json")


def write_progress(key, **kw):
    with open(progress_path(key), "w") as f:
        json.dump(dict(kw, time=time.time()), f)


def cmd_prepare(r):
    key = key_of(r)
    t0 = time.time()

    def log(msg):
        write_progress(key, state="running", message=msg, elapsed=round(time.time() - t0, 1))
    write_progress(key, state="running", message="starting", elapsed=0)
    try:
        st = S.prepare(r["pdf_path"], int(r.get("page", 1)), dpi=int(r.get("dpi", 300)), comp_min_len=float(r.get("comp_min_len", 250)), log=log)
    except Exception:
        write_progress(key, state="failed", message=traceback.format_exc()[-1500:])
        raise
    m = st.model
    res = {"session": key, "faces": len(m.faces), "segments": len(m.segs), "chains": len(st.chains), "dangles": len(m.dangles),
           "image": {k: st.info[k] for k in ("source", "native_dpi", "width", "height")}, "ink_threshold": st.info["ink_threshold"]}
    write_progress(key, state="done", message="ready - next: scan_view / scan_list", elapsed=round(time.time() - t0, 1), result=res)
    return res


def cmd_status(r):
    key = key_of(r)
    p = progress_path(key)
    if not os.path.exists(p):
        return {"state": "none", "message": "no session %r" % key}
    d = json.load(open(p))
    d["session"] = key
    d["age_s"] = round(time.time() - d.get("time", time.time()), 1)
    return d


def load(r):
    return S.load_state(key_of(r)) if hasattr(S, "load_state") else S.State.load(key_of(r))


def cmd_view(r):
    st = load(r)
    return ops.view(st, crop=r.get("crop"), show=tuple(r.get("show", ["faces"])), zoom=r.get("zoom"), max_side=int(r.get("max_side", 1600)),
                    face_ids=set(r["faces"]) if r.get("faces") else None, chain_ids=set(r["edges"]) if r.get("edges") else None,
                    highlight=r.get("highlight"), min_label_area=float(r.get("min_label_area", 120)))


def cmd_list(r):
    return ops.list_items(load(r), r.get("kind", "faces"), r.get("bbox"), float(r.get("min_area", 0)), int(r.get("limit", 150)))


def with_save(fn):
    def run(r):
        st = load(r)
        res = fn(st, r)
        st.save()
        return res
    return run


def cmd_assign(st, r):
    return ops.assign(st, r["items"])


def cmd_unassign(st, r):
    return ops.unassign(st, set(r.get("faces", [])), set(r.get("edges", [])), r.get("layer"))


def cmd_bridges(st, r):
    return ops.bridges(st, r.get("mode", "suggest"), float(r.get("max_gap", 24)), float(r.get("max_angle", 12)), float(r.get("min_ink", 0.0)),
                       set(r["edges"]) if r.get("edges") else None)


def cmd_remove_edges(st, r):
    return ops.remove_edges(st, r["edges"])


def cmd_add_edge(st, r):
    return ops.add_edge(st, r["points"])


def cmd_regularize(st, r):
    res = ops.do_regularize(st, r["faces"], float(r.get("tol_deg", 4.5)), r.get("axis_deg"), float(r.get("max_move", 3.0)))
    return res


def cmd_calibrate(st, r):
    return ops.calibrate(st, r.get("pairs"), r.get("scale"), r.get("cogo_vertices"), r.get("start"), r.get("legs"), r.get("crs_wkid"))


def cmd_cogo(r):
    pts = cogo.traverse(r["start"], r["legs"])
    return {"vertices": [[round(x, 4), round(y, 4)] for x, y in pts], "closure": cogo.closure(pts, r["legs"])}


def cmd_qa(r):
    st = load(r)
    res = ops.run_qa(st, thr=float(r.get("thr", 90)), offset_tol=float(r.get("offset_tol", 1.2)), near_tol=float(r.get("near_tol", 6)))
    if r.get("uncovered"):
        res["uncovered_ink"] = ops.uncovered(st)[:20]
    return res


def cmd_uncovered(r):
    return {"items": ops.uncovered(load(r), int(r.get("min_len", 90)))[:50]}


def cmd_commit(r):
    from scanvec import commit as C
    st = load(r)
    return C.commit(st, r["out_gdb"], set(r["layers"]) if r.get("layers") else None, bool(r.get("replace", True)), r.get("field_types"))


def cmd_ocr(r):
    st = load(r)
    import cv2
    g = np.asarray(st.gray)
    x0, y0, x1, y1 = [int(v) for v in r["crop"]]
    img = np.ascontiguousarray(g[y0:y1, x0:x1])
    ang = float(r.get("rotate", 0.0))
    if ang:
        h, w = img.shape
        M = cv2.getRotationMatrix2D((w / 2, h / 2), ang, 1.0)
        c, s = abs(M[0, 0]), abs(M[0, 1])
        nw, nh = int(h * s + w * c), int(h * c + w * s)
        M[0, 2] += nw / 2 - w / 2
        M[1, 2] += nh / 2 - h / 2
        img = cv2.warpAffine(img, M, (nw, nh), flags=cv2.INTER_CUBIC, borderValue=255)
    scale = float(r.get("scale", 2.0))
    img = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    path = os.path.join(st.dir, "ocr_crop.png")
    cv2.imwrite(path, img)
    exe = r.get("tesseract") or r"C:\Program Files\Tesseract-OCR\tesseract.exe"
    cmd = [exe, path, "stdout", "-l", "eng", "--oem", "1", "--psm", str(r.get("psm", 7))]
    if r.get("whitelist"):
        cmd += ["-c", "tessedit_char_whitelist=" + r["whitelist"]]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    text = p.stdout.strip()
    out = {"text": text, "crop_png": path, "stderr": p.stderr.strip()[:200]}
    try:
        out["azimuth_deg"] = cogo.bearing_to_azimuth(text.replace("'", "-").replace('"', "").replace("°", "-").replace(" ", " "))
    except Exception:
        pass
    return out


SAVING = {"assign": cmd_assign, "unassign": cmd_unassign, "bridges": cmd_bridges, "remove_edges": cmd_remove_edges, "add_edge": cmd_add_edge,
          "regularize": cmd_regularize, "calibrate": cmd_calibrate}
PLAIN = {"prepare": cmd_prepare, "status": cmd_status, "view": cmd_view, "list": cmd_list, "cogo": cmd_cogo, "qa": cmd_qa,
         "uncovered": cmd_uncovered, "commit": cmd_commit, "ocr": cmd_ocr}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--request", required=True)
    ap.add_argument("--summary", required=True)
    a = ap.parse_args()
    r = json.load(open(a.request, encoding="utf-8"))
    cmd = r["cmd"]
    if cmd in SAVING:
        res = with_save(SAVING[cmd])(r)
    elif cmd in PLAIN:
        res = PLAIN[cmd](r)
    else:
        raise SystemExit("unknown cmd %r" % cmd)
    with open(a.summary, "w", encoding="utf-8") as f:
        json.dump(res, f, cls=Enc)


if __name__ == "__main__":
    main()
