"""scanvec.cogo - printed bearing/distance calls -> traverse coordinates, misclosure, area."""
import math
import re
import numpy as np

_BEARING = re.compile(r"^\s*([NS])\s*(\d+)\D+?(\d+)\D+?(\d+(?:\.\d+)?)\D*?([EW])\s*$", re.I)


def bearing_to_azimuth(text):
    """S 88d16'11\" E (degree sign, quotes or plain separators all accepted) -> azimuth degrees clockwise from north"""
    m = _BEARING.match(text)
    if not m:
        raise ValueError("cannot parse bearing %r (expected like S 88-16-11 E)" % text)
    ns, d, mi, s, ew = m.group(1).upper(), int(m.group(2)), int(m.group(3)), float(m.group(4)), m.group(5).upper()
    if mi >= 60 or s >= 60:
        raise ValueError("minutes/seconds out of range in %r" % text)
    ang = d + mi / 60.0 + s / 3600.0
    if ang > 90:
        raise ValueError("bearing angle over 90 degrees: %r" % text)
    return {"NE": ang, "SE": 180 - ang, "SW": 180 + ang, "NW": 360 - ang}[ns + ew]


def traverse(start, legs):
    pts = [tuple(map(float, start))]
    for leg in legs:
        az = math.radians(bearing_to_azimuth(leg["bearing"]))
        d = float(leg["distance"])
        pts.append((pts[-1][0] + d * math.sin(az), pts[-1][1] + d * math.cos(az)))
    return pts


def closure(pts, legs):
    perim = sum(float(l["distance"]) for l in legs)
    mis = math.hypot(pts[-1][0] - pts[0][0], pts[-1][1] - pts[0][1])
    ring = pts[:-1] + [pts[0]]
    area = abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(ring, ring[1:]))) / 2.0
    return {"misclosure": round(mis, 4), "perimeter": round(perim, 3), "precision": ("1:%d" % (perim / mis)) if mis > 1e-9 else "exact",
            "area": round(area, 3)}


def fit_affine(px, ground):
    """least squares affine native-px -> ground. Returns (coeffs a,b,c,d,e,f with X=a*x+b*y+c, Y=d*x+e*y+f; residuals)"""
    px = np.asarray(px, float)
    ground = np.asarray(ground, float)
    if len(px) < 3:
        raise ValueError("need at least 3 point pairs")
    A = np.c_[px, np.ones(len(px))]
    cx = np.linalg.lstsq(A, ground[:, 0], rcond=None)[0]
    cy = np.linalg.lstsq(A, ground[:, 1], rcond=None)[0]
    res = np.hypot(A @ cx - ground[:, 0], A @ cy - ground[:, 1])
    return [float(v) for v in (*cx, *cy)], res
