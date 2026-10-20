"""gp_catalog.py - classify EVERY installed ArcGIS Pro geoprocessing tool from its own parameter metadata.

Run with Pro's python (same --request/--summary contract as the other backend scripts); writes
%LOCALAPPDATA%\\LandTreeAnalyzer\\gp-catalog.json, read by the add-in's MCP permission policy.

Tiers (see McpPolicy.cs):
  read       no dataset is written or modified
  write      creates NEW datasets; `outputs` = parameter indexes of the outputs (checked against the allowed folders)
  inplace    modifies an existing dataset; `targets` = parameter indexes of that dataset (must be inside the allowed folders)
  review     creates data in a way the parameters do not make explicit (derived workspace/file): denied until the user allows it
  dangerous  deletes / disables / publishes / administers: never runs from the MCP
"""
import argparse
import json
import os
import re
import sys

import arcpy

OUT = os.path.join(os.environ.get("LOCALAPPDATA", ""), "LandTreeAnalyzer", "gp-catalog.json")

# outward-facing or server/portal administration
DENY_ALIASES = {"server", "agolservices", "geoanalytics", "gapro"}
DANGER_NAME = re.compile(r"^(Delete|Truncate|Remove|Drop|Compact|Rename|Publish|Share|Upload|Sign|Register|Unregister|Deploy|Overwrite|"
                         r"Disable|Enable|Uninstall|Install|Purge|Reset|Clear|Replace|Detach|Attach|Rebuild|Reconcile|Post|Switch|Import|"
                         r"Export(Topology|Mosaic)|Create(Replica|Version|DatabaseUser|Role|EnterpriseGeodatabase|Database(Sequence|Connection))|"
                         r"Alter(Version|Domain|Replica)|Change(Privileges|Version)|Grant|Revoke|Migrate|Synchronize|Unregister)", re.I)
DANGER_EXACT = {"Integrate_management", "CopyRasterCatalogItems_management"}
# derived layer outputs that are NOT data changes (selection / layer display)
LAYER_ONLY = re.compile(r"^(SelectLayerBy|ApplySymbology|MakeFeatureLayer|MakeTableView|MakeRasterLayer|MakeXY|MakeQuery|MakeMosaicLayer|"
                        r"MakeImageServer|SaveToLayerFile|Make3DFeature|GetCount|GetCellValue|GetRasterProperties|CalculateStatistics|"
                        r"SetLayer|SetRasterProperties|BuildRasterAttributeTable)", re.I)
DATASET_TYPES = {"Feature Class", "Raster Dataset", "File", "Table", "Folder", "LAS Dataset", "TIN", "Workspace", "Relationship Class",
                 "Address Locator", "Mosaic Dataset", "Feature Dataset", "Graph", "Data Element", "Text File", "Layer File", "Dataset",
                 "CAD Drawing Dataset", "Interop Destination Dataset", "Toolbox", "Network Dataset", "Geostatistical Layer"}
LAYER_TYPES = {"Feature Layer", "Table View", "Raster Layer", "Layer", "Group Layer", "Mosaic Layer", "LAS Dataset Layer", "Scene Layer",
               "Building Layer", "Voxel Layer", "Diagram Layer", "Graphics Layer", "KML Layer", "Network Dataset Layer", "TIN Layer",
               "Trajectory Layer", "Network Analyst Layer", "Building Scene Layer"}
# tools whose expression / code block is executed as code
CODE_TOOLS = {"CalculateField_management", "CalculateFields_management", "RasterCalculator_sa", "Calculate_Value_management",
              "CalculateValue_management", "Con_sa", "ReclassifyField_management", "CalculateGeometryAttributes_management"}


def canon(t):
    n, a = t.rsplit("_", 1)
    return "%s.%s" % (a, n)


def dts(p):
    d = p.datatype
    return d if isinstance(d, list) else [d]


def classify(t):
    name, alias = t.rsplit("_", 1)
    try:
        ps = arcpy.GetParameterInfo(t)
    except Exception as e:
        return {"tier": "dangerous", "reason": "metadata unavailable (%s)" % e, "outputs": [], "targets": [], "params": []}
    params = [{"i": i, "n": p.name, "dir": p.direction, "type": p.parameterType, "dt": dts(p), "deps": list(p.parameterDependencies or [])}
              for i, p in enumerate(ps)]
    if alias in DENY_ALIASES:
        return {"tier": "dangerous", "reason": "server / portal / big-data toolbox (%s): outward-facing" % alias, "outputs": [], "targets": [], "params": params}
    if DANGER_NAME.match(name) or t in DANGER_EXACT:
        return {"tier": "dangerous", "reason": "name suggests it deletes, disables, publishes or administers data", "outputs": [], "targets": [], "params": params}
    outputs = [p["i"] for p in params if p["dir"] == "Output" and p["type"] != "Derived" and any(d in DATASET_TYPES for d in p["dt"])]
    layer_outs = [p for p in params if p["dir"] == "Output" and p["type"] != "Derived" and all(d in LAYER_TYPES for d in p["dt"])]
    derived_inplace = [p for p in params if p["dir"] == "Output" and p["type"] == "Derived" and p["deps"]
                       and any(d in LAYER_TYPES or d in DATASET_TYPES for d in p["dt"])]
    derived_data = [p for p in params if p["dir"] == "Output" and p["type"] == "Derived" and not p["deps"]
                    and any(d in DATASET_TYPES for d in p["dt"])]
    if outputs:
        return {"tier": "write", "reason": "creates new dataset(s)", "outputs": outputs, "targets": [], "params": params}
    if derived_inplace and not LAYER_ONLY.match(name):
        targets = sorted({d for p in derived_inplace for d in p["deps"][:1]})
        return {"tier": "inplace", "reason": "modifies its input dataset", "outputs": [], "targets": targets, "params": params}
    WS = {"out_path", "out_folder_path", "out_dataset_path", "out_workspace", "workspace", "out_gdb", "out_location", "out_folder"}
    NM = {"out_name", "out_dataset_name", "out_feature_class_name", "out_table_name", "out_raster_name", "out_fc_name", "out_gdb_name"}
    ws_i = [p["i"] for p in params if p["dir"] == "Input" and p["n"] in WS]
    nm_i = [p["i"] for p in params if p["dir"] == "Input" and p["n"] in NM]
    if derived_data and ws_i and nm_i and not LAYER_ONLY.match(name):
        return {"tier": "write", "reason": "creates a new dataset at <workspace>/<name>", "outputs": [], "targets": [], "join": [ws_i[0], nm_i[0]],
                "params": params}
    if derived_data and not LAYER_ONLY.match(name):
        return {"tier": "review", "reason": "creates data at a location the parameters do not make explicit (derived output)", "outputs": [], "targets": [], "params": params}
    return {"tier": "read", "reason": "no dataset is written or modified" + (" (in-memory layer output)" if layer_outs else ""), "outputs": [], "targets": [], "params": params}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--request")
    ap.add_argument("--summary")
    a = ap.parse_args()
    out = OUT
    if a.request and os.path.exists(a.request):
        out = json.load(open(a.request)).get("out", OUT)
    info = arcpy.GetInstallInfo()
    tools = {}
    for t in arcpy.ListTools():
        c = classify(t)
        try:
            usage = arcpy.Usage(t)
        except Exception:
            usage = ""
        c["usage"] = (usage or "").strip()
        c["code"] = t in CODE_TOOLS
        tools[canon(t)] = c
    counts = {}
    for c in tools.values():
        counts[c["tier"]] = counts.get(c["tier"], 0) + 1
    cat = {"pro_version": info.get("Version"), "tool_count": len(tools), "tiers": counts, "tools": tools}
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(cat, f)
    if a.summary:
        with open(a.summary, "w", encoding="utf-8") as f:
            json.dump({"path": out, "pro_version": info.get("Version"), "tool_count": len(tools), "tiers": counts}, f)
    print(json.dumps({"tool_count": len(tools), "tiers": counts}))


if __name__ == "__main__":
    main()
