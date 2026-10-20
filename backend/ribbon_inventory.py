"""ribbon_inventory.py - inventory of ArcGIS Pro's ribbon (tabs / groups / commands) read from Pro's own DAML files.

Writes %LOCALAPPDATA%\\LandTreeAnalyzer\\ribbon-catalog.json:
  {pro_version, counts, tabs: {tab_id: {caption, source, groups:[group_id]}}, groups: {group_id: {caption, controls:[id]}},
   commands: {id: {kind, caption, tooltip, source, className, tab, group, condition, category}}}
Command ids are what FrameworkApplication.GetPlugInWrapper(id) accepts, so the add-in can execute them.
"""
import argparse
import glob
import json
import os
import re
import xml.etree.ElementTree as ET

ROOT = r"C:\Program Files\ArcGIS\Pro"
OUT = os.path.join(os.environ.get("LOCALAPPDATA", ""), "LandTreeAnalyzer", "ribbon-catalog.json")
CONTROL_KINDS = {"button", "tool", "toggleButton", "comboBox", "editBox", "gallery", "splitButton", "menu", "toolPalette", "buttonPalette",
                 "checkBox", "customControl", "colorPicker", "dynamicMenu", "labelControl", "palette", "searchBox", "tabControl",
                 "customDynamicMenu", "dynamicGallery", "inlineGallery", "toolbar", "buttonGroup"}


def local(tag):
    return tag.rsplit("}", 1)[-1]


def clean(s):
    return re.sub(r"\s+", " ", (s or "")).strip()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--request")
    ap.add_argument("--summary")
    a = ap.parse_args()
    tabs, groups, commands = {}, {}, {}
    files = sorted(glob.glob(os.path.join(ROOT, "**", "*.daml"), recursive=True))
    for f in files:
        src = os.path.relpath(f, ROOT)
        try:
            tree = ET.parse(f)
        except Exception:
            continue
        for el in tree.iter():
            k = local(el.tag)
            if k == "tab" and el.get("id"):
                grp = [g.get("refID") for g in el if local(g.tag) == "group" and g.get("refID")]
                t = tabs.setdefault(el.get("id"), {"caption": el.get("caption"), "source": src, "groups": []})
                t["groups"] = list(dict.fromkeys(t["groups"] + grp))
                if el.get("caption") and not t.get("caption"):
                    t["caption"] = el.get("caption")
            elif k == "group" and el.get("id"):
                ctl = []
                for c in el:
                    if local(c.tag) in CONTROL_KINDS and c.get("refID"):
                        ctl.append(c.get("refID"))
                g = groups.setdefault(el.get("id"), {"caption": el.get("caption"), "source": src, "controls": []})
                g["controls"] = list(dict.fromkeys(g["controls"] + ctl))
            if k in CONTROL_KINDS and el.get("id"):
                tip = ""
                for c in el:
                    if local(c.tag) == "tooltip":
                        tip = clean("".join(c.itertext()))
                        break
                commands[el.get("id")] = {"kind": k, "caption": el.get("caption"), "tooltip": tip[:300], "source": src,
                                          "className": el.get("className"), "condition": el.get("condition"), "category": el.get("categoryRefID"),
                                          "keytip": el.get("keytip")}
    # back-links: which tab/group does a command live in
    cmd_group = {}
    for gid, g in groups.items():
        for c in g["controls"]:
            cmd_group.setdefault(c, gid)
    grp_tab = {}
    for tid, t in tabs.items():
        for g in t["groups"]:
            grp_tab.setdefault(g, tid)
    for cid, c in commands.items():
        g = cmd_group.get(cid)
        c["group"] = g
        c["tab"] = grp_tab.get(g) if g else None
    kinds = {}
    for c in commands.values():
        kinds[c["kind"]] = kinds.get(c["kind"], 0) + 1
    ver = ""
    try:
        import arcpy
        ver = arcpy.GetInstallInfo().get("Version", "")
    except Exception:
        pass
    cat = {"pro_version": ver, "files": len(files), "counts": {"tabs": len(tabs), "groups": len(groups), "commands": len(commands), "kinds": kinds},
           "tabs": tabs, "groups": groups, "commands": commands}
    out = OUT
    if a.request and os.path.exists(a.request):
        out = json.load(open(a.request)).get("out", OUT)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    json.dump(cat, open(out, "w", encoding="utf-8"))
    res = {"path": out, "pro_version": ver, "counts": cat["counts"]}
    if a.summary:
        json.dump(res, open(a.summary, "w", encoding="utf-8"))
    print(json.dumps(res))


if __name__ == "__main__":
    main()
