"""Closed faces of the drawing: white regions enclosed by the skeleton of the ink (boundary = stroke centre line)."""
import sys, os, json, numpy as np, cv2
sp = r"C:\Users\AHMEDS~1\AppData\Local\Temp\claude\c--Users-ahmedseko-Documents-GitHub-arcgis\230945df-71ce-4466-948a-46143352069a\scratchpad"
sys.path.insert(0, sp)
import nv, atlas
from scipy import ndimage as ndi

_cache = {}


def compute(close=1, amin=60, amax=400000):
    if "f" in _cache:
        return _cache["f"]
    sc = nv.Scan()
    sk = atlas.skeleton(sc)
    d = cv2.dilate(sk.astype(np.uint8), np.ones((3, 3), np.uint8), iterations=close) > 0
    free = ~d
    lab, n = ndi.label(free)                       # 4-connected white regions
    sizes = ndi.sum(free, lab, range(1, n + 1))
    border = set(np.unique(np.concatenate([lab[0], lab[-1], lab[:, 0], lab[:, -1]])))
    objs = ndi.find_objects(lab)
    faces = []
    for i in range(n):
        if (i + 1) in border or not (amin <= sizes[i] <= amax):
            continue
        sl = objs[i]
        faces.append({"id": len(faces) + 1, "lab": i + 1, "area": float(sizes[i]), "sl": sl,
                      "cy": (sl[0].start + sl[0].stop) / 2, "cx": (sl[1].start + sl[1].stop) / 2})
    _cache["f"] = (sc, lab, faces, close)
    return _cache["f"]


def polygon(face_ids, eps=1.6, grow=None, fill=0):
    """outline (native px) of the union of the given faces, pushed out to the stroke centre line"""
    sc, lab, faces, close = compute()
    by = {f["id"]: f for f in faces}
    y0 = min(by[i]["sl"][0].start for i in face_ids) - 6; y1 = max(by[i]["sl"][0].stop for i in face_ids) + 6
    x0 = min(by[i]["sl"][1].start for i in face_ids) - 6; x1 = max(by[i]["sl"][1].stop for i in face_ids) + 6
    m = np.isin(lab[y0:y1, x0:x1], [by[i]["lab"] for i in face_ids]).astype(np.uint8)
    # when several cells are merged, close the thin walls between them
    if len(face_ids) > 1:
        m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((2 * (close + 2) + 1, 2 * (close + 2) + 1), np.uint8))
    if fill:   # close narrow notches (hatch ticks poke into the face) and fill holes (text inside the face)
        k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * fill + 1, 2 * fill + 1))
        m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, k)
        cs0, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        m = np.zeros_like(m); cv2.drawContours(m, cs0, -1, 1, -1)
    m = cv2.dilate(m, np.ones((3, 3), np.uint8), iterations=grow if grow is not None else close)
    cs, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    c = max(cs, key=cv2.contourArea)
    ap = cv2.approxPolyDP(c, eps, True).reshape(-1, 2).astype(float)
    return [(x + x0 + 0.5, y + y0 + 0.5) for x, y in ap]


def view(crop, zoom, path, min_area=0, label=True):
    sc, lab, faces, close = compute()
    x0, y0, x1, y1 = [int(v) for v in crop]
    img = cv2.cvtColor(sc.g[y0:y1, x0:x1], cv2.COLOR_GRAY2BGR)
    img = cv2.resize(img, None, fx=zoom, fy=zoom, interpolation=cv2.INTER_CUBIC)
    rng = np.random.RandomState(3)
    sub = lab[y0:y1, x0:x1]
    for f in faces:
        if f["area"] < min_area:
            continue
        m = (sub == f["lab"])
        if not m.any():
            continue
        mm = cv2.resize(m.astype(np.uint8), None, fx=zoom, fy=zoom, interpolation=cv2.INTER_NEAREST) > 0
        col = np.array([int(v) for v in rng.randint(60, 255, 3)])
        img[mm] = (0.55 * img[mm] + 0.45 * col).astype(np.uint8)
        if label:
            ys, xs = np.nonzero(m)
            cx, cy = int(xs.mean() * zoom), int(ys.mean() * zoom)
            cv2.putText(img, str(f["id"]), (cx - 8, cy + 4), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 3, cv2.LINE_AA)
            cv2.putText(img, str(f["id"]), (cx - 8, cy + 4), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1, cv2.LINE_AA)
    cv2.imwrite(path, img)

