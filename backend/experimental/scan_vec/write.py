from common import *
import pickle
L = pickle.load(open(sp + r"\final_lines.pkl", "rb"))["lines"]
B = pickle.load(open(sp + r"\bld3.pkl", "rb"))
P = pickle.load(open(sp + r"\pts2.pkl", "rb"))


def gp(pt):
    x, y = p2g(pt[0], pt[1]); return arcpy.Point(x, y)

n = {}
# ---- lines
by_layer = {}
for (lay, oid), v in L.items():
    by_layer.setdefault(lay, {})[oid] = v["pts"]
for lay, d in by_layer.items():
    fc = GDB + "\\" + lay
    sr = arcpy.Describe(fc).spatialReference
    cnt = 0
    with arcpy.da.UpdateCursor(fc, ["OID@", "SHAPE@"]) as cur:
        for row in cur:
            if row[0] in d:
                row[1] = arcpy.Polyline(arcpy.Array([gp(p) for p in d[row[0]]]), sr)
                cur.updateRow(row); cnt += 1
    n[lay] = cnt
# ---- buildings
fc = GDB + "\\SV_Buildings"; sr = arcpy.Describe(fc).spatialReference
cnt = 0
with arcpy.da.UpdateCursor(fc, ["OID@", "SHAPE@"]) as cur:
    for row in cur:
        if row[0] in B["final"]:
            pts = B["final"][row[0]]
            row[1] = arcpy.Polygon(arcpy.Array([gp(p) for p in pts]), sr)
            cur.updateRow(row); cnt += 1
n["SV_Buildings"] = cnt
new = [(100, "steps of rear dwelling stoop, north side"), (101, "deck steps, east end of main dwelling")]
# idempotent: update an existing row with that note, insert only when missing
existing = {r[1]: r[0] for r in arcpy.da.SearchCursor(fc, ["OID@", "note"])}
with arcpy.da.UpdateCursor(fc, ["OID@", "note", "SHAPE@"]) as cur:
    for row in cur:
        for k, note in new:
            if row[1] == note and k in B["final"]:
                row[2] = arcpy.Polygon(arcpy.Array([gp(p) for p in B["final"][k]]), sr); cur.updateRow(row)
with arcpy.da.InsertCursor(fc, ["SHAPE@", "type", "label", "note"]) as cur:
    for k, note in new:
        if k in B["final"] and note not in existing:
            cur.insertRow([arcpy.Polygon(arcpy.Array([gp(p) for p in B["final"][k]]), sr), "Steps", "", note])
# ---- points
for lay in ("SV_Monuments", "SV_Structures"):
    fc = GDB + "\\" + lay; sr = arcpy.Describe(fc).spatialReference; cnt = 0
    with arcpy.da.UpdateCursor(fc, ["OID@", "SHAPE@"]) as cur:
        for row in cur:
            key = (lay, row[0])
            if key in P and "COGO" not in P[key][1] and "kept" not in P[key][1]:
                x, y = p2g(*P[key][0])
                row[1] = arcpy.PointGeometry(arcpy.Point(x, y), sr)
                cur.updateRow(row); cnt += 1
    n[lay] = cnt
print("updated rows:", n)
print("buildings now:", arcpy.management.GetCount(GDB + "\\SV_Buildings")[0])
