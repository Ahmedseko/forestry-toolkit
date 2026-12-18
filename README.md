# Forestry Toolkit (ArcGIS Pro Add-in)

<div align="center">

<img src="docs/images/banner.png" alt="Forestry Toolkit: ArcGIS Pro add-in for forestry and geospatial analysis" width="720">

[![Stars](https://img.shields.io/github/stars/Ahmedseko/forestry-toolkit?style=flat-square)](https://github.com/Ahmedseko/forestry-toolkit/stargazers)
[![License: MIT](https://img.shields.io/badge/license-MIT-green?style=flat-square)](LICENSE)
[![Last commit](https://img.shields.io/github/last-commit/Ahmedseko/forestry-toolkit?style=flat-square)](https://github.com/Ahmedseko/forestry-toolkit/commits/main)
[![Release](https://img.shields.io/github/v/release/Ahmedseko/forestry-toolkit?style=flat-square)](https://github.com/Ahmedseko/forestry-toolkit/releases/latest)

[![ArcGIS Pro 3.x](https://img.shields.io/badge/ArcGIS_Pro-3.x-1a1a1a?style=flat-square)](#build--deploy)
[![Download .esriAddinX](https://img.shields.io/badge/%E2%AC%87_Download-ForestryToolkit.esriAddinX-0078D4?style=flat-square)](https://github.com/Ahmedseko/forestry-toolkit/releases/latest)
[![Sponsor](https://img.shields.io/badge/%E2%99%A5_Sponsor-Ahmedseko-db61a2?style=flat-square)](https://github.com/sponsors/Ahmedseko)

[Releases](https://github.com/Ahmedseko/forestry-toolkit/releases) · [Devlog](docs/DEVLOG.md) · [Report an Issue](https://github.com/Ahmedseko/forestry-toolkit/issues) · [Sponsor](#support-the-project)

</div>

An ArcGIS Pro dockpane and ribbon tab for timber cruising / forestry work:
land clearing and road/trail extraction from drone orthophotos, tree and oil
palm detection, fishnet grids, field-data import (Excel, geotagged photos,
photo OCR), NASA FIRMS fire hotspots, sliver/biomass/slope/riparian
analysis, a cruising summary report, GPX export, and a photo popup tool.
It also runs a local [MCP server](#ai-assistant-mcp) so an AI assistant (Claude
Code, Claude Desktop, or any MCP client) can drive ArcGIS Pro — 53 tools,
behind a permission policy and an approval panel you control.

Tree/oil palm detection is a port of the author's own QGIS plugin,
LandTree Analyzer. It's still being tuned for accuracy — see
[Known limitations](#known-limitations) before trusting a count from it.

![Land Clearing Detection result: cleared ground outlined in yellow over a drone orthophoto of tropical forest](docs/images/land-clearing-result.png)

## Install

**Requirements:** Windows and a licensed copy of
[ArcGIS Pro](https://www.esri.com/en-us/arcgis/products/arcgis-pro/overview) 3.x
(the add-in uses Pro's own libraries and Python and does not include them).
Spatial Analyst is needed only for Slope from DEM.

1. Download `ForestryToolkit-<version>.esriAddinX` from the
   [latest release](https://github.com/Ahmedseko/forestry-toolkit/releases/latest).
2. Close ArcGIS Pro, double-click the file, and click **Install Add-In** in the
   dialog (the add-in is unsigned, so this prompt is expected).
3. Open ArcGIS Pro and look for the **Forestry Toolkit** ribbon tab.

The Oil Palm detector and some MCP tools need extra Python packages; see
[Python backend](#python-backend). To build from source instead, see
[Build & deploy](#build--deploy).

## Demos

Screen captures from ArcGIS Pro, hosted as [release assets](https://github.com/Ahmedseko/forestry-toolkit/releases/tag/demo-videos) (compressed from the originals) since git history is the wrong place for video files.

<table>
<tr>
<td width="50%">

**Flight Mission Planner** — survey polygon in, coverage flight lines + battery split out.

<video src="https://github.com/Ahmedseko/forestry-toolkit/releases/download/demo-videos/flight-mission-planner.mp4" controls width="100%"></video>

</td>
<td width="50%">

**NASA FIRMS Fire Hotspots** — loading satellite-detected fire hotspots over the current map extent.

<video src="https://github.com/Ahmedseko/forestry-toolkit/releases/download/demo-videos/nasa-firms.mp4" controls width="100%"></video>

</td>
</tr>
</table>

## Features

Open the **Forestry Toolkit** ribbon tab, then the **Forestry Toolkit**
button. The panel has 8 tabs.

![The Forestry Toolkit ribbon tab in ArcGIS Pro: Forestry Toolkit, Asisten MCP, Photo Popup, Detect Trees and Cancel buttons](docs/images/ribbon.png)

### Prepare

- **Flight Mission Planner** — plans a drone survey before you fly it. Set
  altitude, GSD, camera size, overlap, flight direction, speed, and a
  per-battery time budget; generates a lawnmower coverage plan (waypoints +
  flight lines), split into battery-sized parts. Export as **Litchi CSV**
  (most DJI consumer drones — DJI Fly has no waypoint import) or **DJI Pilot
  2 KMZ** (enterprise models only). **Suggest** picks the flight direction
  that needs the fewest coverage lines. **Corridor mode** follows a winding
  river/road/pipeline instead of one fixed direction. **Cross-hatch** adds a
  perpendicular second pass for better 3D reconstruction.
- **Fishnet Generator** — grid over a polygon's extent, clipped to its
  shape, with a `Cell_ID` field per cell.
- **Export to GPX** — any point/line/polygon layer to GPX, for Garmin
  BaseCamp/Connect or any GPX-reading GPS device.

### Field Data

- **Import Timber Cruising Excel** — imports a `TREE DATA` sheet (species,
  diameter, height, volume, X/Y). Template downloadable from the panel; pick
  an Indonesian UTM zone or enter a WKID.
- **Geotagged Field Photos** — turns geotagged JPEGs into a point layer,
  one point per photo, with the photo attached.
- **Photo Coordinate OCR** — for photos with coordinates burned into the
  image (a "GPS Map Camera"-style watermark) instead of EXIF GPS. Runs
  offline (bundled Tesseract). Shows a review window to check/correct each
  detected coordinate before creating any points.

### Analyze

- **Tree Detection** — Natural Forest (ExG + Gaussian matched filter) or Oil
  Palm Plantation (YOLOv8n ONNX) profile. Runs as a background subprocess,
  loads a point layer (green = forest, red = oil palm). Not yet
  accuracy-validated — see [Known limitations](#known-limitations).
- **Land Clearing Detection** — flags bare/cleared ground using the same
  vegetation signal as Tree Detection, inverted. Ponds/rivers are excluded
  automatically. Chunked, so it handles large orthophotos.
- **Color Reference Sampler** — click points on the map to build a labeled
  RGB/ExG dataset, used to calibrate the Land Clearing / Road Extraction
  thresholds against real imagery instead of eyeballing screenshots.
- **Road/Trail Extraction** — skeletonizes the bare-ground mask into
  road/trail centerlines. See [docs/DEVLOG.md](docs/DEVLOG.md) for the
  accuracy-tuning history.
- **Compare Changes** — diffs two Tree Detection runs of the same site over
  time into "Lost" (likely felled) and "New" (likely regrowth) point layers.
- **NASA FIRMS Fire Hotspots** — active-fire points over the current map
  extent, from VIIRS (3 satellites) + MODIS, shown as a heat map. Needs a
  free `MAP_KEY` from
  [firms.modaps.eosdis.nasa.gov](https://firms.modaps.eosdis.nasa.gov),
  entered once on the Settings tab.
- **Sliver Polygon Detection** — auto-calibrates against the layer's own
  median part size and selects the flagged slivers on the map.
- **Biomass & Carbon Estimation** — adds `Biomass_kg`/`Carbon_kg` fields
  from a `Volume` field, using editable wood-density/BEF/carbon constants.
- **Slope from DEM** — classified into forestry accessibility bands (easy /
  moderate / difficult / restricted) instead of a plain grayscale stretch.
  Needs a licensed Spatial Analyst extension.
- **Riparian Buffer Check** — buffers a river layer and intersects it with
  a planning polygon at whatever buffer distance you set.
- **Cruising Summary Report** — species x volume summary spreadsheet from a
  point layer with `Volume` and `Species` fields.

Most long-running features can be cancelled mid-run (cooperative — it
finishes the current step first). The exceptions are single quick GP calls
where a Cancel button wouldn't do anything useful.

### Other tabs

- **Favorites** — star layers you use often without touching their name or
  legend text (a separate JSON store, keyed per project).
- **History** — a running log of every result across every feature, newest
  first, capped at 200 entries.
- **Settings** — advanced detection parameters, AI vision validation keys
  (Gemini/OpenAI/Claude, DPAPI-encrypted, optional — used to double-check
  Tree Detection results), FIRMS API key, fishnet/cruising/biomass defaults.
- **Help** / **About** — full how-to-use guide. The whole panel, not just
  this tab, switches between English and Indonesian from here.

### Photo Popup (ribbon tool)

A map click tool for viewing a point's attached photo inline — ArcGIS Pro's
native popup only lists fields, not the photo. Click **Photo Popup** in the
ribbon, then click a point that has a photo attachment. Press **Esc** or
switch to the Explore tool to get normal left-click panning back.

## AI assistant (MCP)

The add-in starts an [MCP](https://modelcontextprotocol.io) server inside ArcGIS Pro at
startup (`McpServer.cs`, `http://127.0.0.1:8765/mcp/`, localhost only), so Claude Code,
Claude Desktop or any MCP client can look at your project, run tools and make edits while
you watch. Open the **Asisten MCP** panel from the ribbon (English by default, EN | ID
switch in the panel). It shows:

- the tool currently running, with progress and a learned time estimate;
- **approval prompts** for risky actions (deleting data, overwriting) — nothing destructive
  runs until you click Allow;
- a **Stop** button, a **Pause MCP** switch (every call is rejected while paused), and an
  option to make the map follow the work;
- a history of calls, usage stats, and a copy-address button for connecting a client.

<img src="docs/images/mcp-panel.png" alt="The Asisten MCP panel: server status, Pause MCP, recent activity, and safety rules" width="360">

Auth is a bearer token generated on first run, kept in
`%LOCALAPPDATA%\LandTreeAnalyzer\mcp-token.txt`:

```powershell
claude mcp add --transport http arcgis http://127.0.0.1:8765/mcp/ --header "Authorization: Bearer $(Get-Content $env:LOCALAPPDATA\LandTreeAnalyzer\mcp-token.txt)"
```

### What it can do (53 tools)

| Area | Tools |
|---|---|
| Forestry analysis | `detect_trees`, `detect_land_clearing`, `extract_roads` (same defaults as the Analyze tab, no AI validation) |
| Project and map | `project_info`, `map_list`, `map_open`, `map_extent`, `map_zoom`, `project_save` |
| Layers | `list_layers`, `layer_info`, `layer_add`, `layer_remove`, `layer_visibility`, `layer_style`, `layer_labels`, `layer_definition_query`, `layer_select`, `selection_clear`, `layer_features`, `field_statistics` |
| Bookmarks and layouts | `bookmark_list/add/apply/remove`, `layout_list`, `layout_export` |
| Editing | `edit_attributes`, `edit_add_features`, `edit_delete_features` |
| Geoprocessing | `gp_search`, `gp_tool_info`, `gp_policy`, `run_geoprocessing` — about 2,000 Pro tools, each classified from its own parameter metadata |
| Ribbon | `ribbon_tabs`, `ribbon_search`, `ribbon_info`, `ribbon_run` — Pro's ribbon commands, from its own DAML |
| PDF and scan digitizing | `pdf_add_to_map`, `pdf_view`, `digitize_features`, `digitize_cogo`, and the `scan_*` set below |

Layers can be referred to by a friendly name: partial matches work, and `@selected` means
the layer you have selected in the Contents pane.

### Safety model

The assistant never gets a free hand. Every call goes through `McpPolicy.cs`:

| Geoprocessing tier | Rule |
|---|---|
| read | runs freely |
| write | creates **new** data only: every output must be a path that does not exist yet, inside the allowed folders |
| in-place | modifies existing data, only if it already lives inside the allowed folders |
| review | creates data somewhere its parameters do not state: denied until you allow it |
| dangerous | deletes, disables, publishes or administers: never runs |

Tools missing from the catalog are denied, and tools that execute code (Calculate Field,
Raster Calculator, ...) also pass a code-token guard. Feature deletion is off by default and
capped at 5,000 edited features per call. Ribbon commands are limited to the Mapping and
Layout modules unless you extend the allow-list. You can tighten or loosen all of this in
`%LOCALAPPDATA%\LandTreeAnalyzer\mcp-policy.json`; a broken policy file falls back to the
strict defaults, and every decision is written to `mcp-audit.log` in the same folder.

### PDF digitizing

For accurate PDF work: calibrate `pdf_add_to_map` with `control_points` (e.g. parcel corners from
`digitize_cogo`) instead of a plain scale - the affine fit absorbs scanner skew and reports residuals.
`digitize_features` takes `snap: true`, so vertices only have to be read roughly; they are fitted to
the drawn linework on the scan. `pdf_view` with `overlay` draws project feature classes on the scan
for QA. Give every attribute in `fields` on a layer's first call (adding fields later fails once
the layer is open in Pro); `replace: true` empties a class without needing a schema lock.

PDF rendering uses `pypdfium2`, not part of ArcGIS Pro's Python; install it once:

```powershell
& "C:\Program Files\ArcGIS\Pro\bin\Python\envs\arcgispro-py3\python.exe" -m pip install --target "$env:LOCALAPPDATA\LandTreeAnalyzer\pylibs" pypdfium2
```

### Scan digitizing (graph-first): `scan_*` tools

For scanned plans use the `scan_*` tools (backend: `backend/scan_cli.py` + `backend/scanvec/`), not `digitize_*`:

1. `scan_prepare` reads the embedded scan at native resolution, thins ink to a skeleton, builds a planar graph with ONE shared
   vertex table and fits every straight edge to the grayscale (sub-pixel). Dashed and faint lines become overlay edges.
2. `scan_view` / `scan_list` show numbered faces, edges and vertices - the assistant picks **ids**, never coordinates.
3. `scan_assign` labels faces/edges/points; `scan_calibrate` (from `scan_cogo` corners) fits pixel -> ground;
   `scan_edit` regularizes (exact parallel/perpendicular per building cluster), closes breaks, removes noise edges.
4. `scan_qa` must pass before `scan_commit` (overlap, stroke-centre offset, near-miss ends); commit reads layers back.

Because neighbouring faces share vertices, polygons cannot overlap or leave gaps. Regression test with known geometry:
`python -m scanvec.selftest` (synthetic drawing, measured IoU / boundary error in pixels).
Measured on a real land-survey scan: houses IoU 0.99 vs hand work, calibration RMS 0.05 ft from five parcel corners.

## Architecture

Native .NET UI, detection logic in Python (run through ArcGIS Pro's own
bundled Python). The detection pipeline is numpy/scipy-heavy and has been
through a lot of tuning against the QGIS plugin it's ported from — rewriting
it in C# would risk reintroducing bugs that pipeline already fixed.

```text
ArcGIS Pro process (.NET)
  Ribbon tab / buttons  ->  DockPane (WPF UI)  <-  Map click tools
  MCP server (127.0.0.1:8765)  ->  permission policy  ->  Pro SDK / GP / ribbon
      ^                              + Asisten MCP approval panel, audit log
      |  Claude Code / Claude Desktop / any MCP client
          |
          |  raster/layer paths + parameters
          v
Python subprocess (Pro's own conda env)
  PythonBackendService.cs  ->  backend/*.py
  numpy / scipy / scikit-image, ExG + Gaussian filter, YOLOv8 / U-Net (ONNX)
          |                          .
          |  mask / points / lines   . candidate crops (optional, your own key)
          v                          v
  arcpy GP tools              AI vision check (Gemini / OpenAI / Claude)
          |                          .
          |  <........ accept / reject
          v
Feature class in the project gdb  ->  loaded onto the map, symbolized

Progress and stage text flow back from the subprocess to the DockPane.
```

```text
├── src/TreeCounterAddin/   .NET add-in - ribbon button + WPF DockPane (UI)
└── backend/                Python port of qgis_plugin/tree_counter, invoked
                             as a subprocess by PythonBackendService.cs
```

Key files:

- `TreeCounterModule.cs` — module registration.
- `TreeCounterDockpaneViewModel.cs` / `TreeCounterDockpaneView.xaml` — the
  panel itself.
- `PythonBackendService.cs` — shells out to
  `arcgispro-py3\python.exe backend/detect.py`, reads back a JSON summary.
- `McpServer.cs` — the MCP endpoint and tool list; `McpPolicy.cs` — the
  permission rules and audit log; `McpSdk.cs` / `McpGp.cs` / `McpRibbon.cs` —
  Pro SDK, geoprocessing and ribbon tools; `McpPanelViewModel.cs` — the
  Asisten MCP panel.
- `backend/scanvec/` — graph-first scan digitizing engine behind the `scan_*`
  tools; `backend/gp_catalog.py` and `backend/ribbon_inventory.py` build the
  geoprocessing and ribbon catalogs from Pro's own metadata.
- `backend/raster_io.py` — reads an RGB(+alpha) raster via
  `arcpy.RasterToNumPyArray`, shared by `detector.py` and `yolo_detector.py`.
- `backend/detector.py` — ExG + Gaussian matched filter (Natural Forest
  profile, and the Oil Palm fallback when the YOLO model isn't available).
- `backend/yolo_detector.py` — local YOLOv8n ONNX, the primary Oil Palm
  detector (F1 90.4% vs. 72.7% for the older hybrid path, measured on the
  author's own test tiles — not an independent validation; see
  [docs/DEVLOG.md](docs/DEVLOG.md)).
- `backend/detect.py` — CLI entry point: runs the right algorithm per
  profile, writes a feature class + JSON summary.
- `backend/land_clearing.py` — inverse of tree detection: low vegetation
  greenness = bare/cleared ground. Writes a raster mask instead of the QGIS
  original's GDAL/OGR polygon output, so this add-in has no GDAL/OGR
  dependency.
- `backend/detect_clearing.py` — CLI entry point for land clearing: scans,
  vectorizes, filters by minimum area, writes the result.
- `backend/compare_detections.py` — CLI entry point for Compare Changes.

## Build & deploy

Requires **.NET 10 SDK** (`winget install Microsoft.DotNet.SDK.10`).

**With the full Visual Studio IDE**: open `TreeCounterPro.sln`, hit Build.
Esri's `PackageArcGISContents` target packages the `.esriAddinX` and
registers it automatically.

**With just the `dotnet` CLI / VS Build Tools**: Esri's packaging target
needs an inline `CodeTaskFactory` task that .NET Core MSBuild doesn't
support, so `dotnet build` alone can't package it. Use `deploy.ps1` instead
— it builds via `dotnet build`, then zips into a `.esriAddinX` and calls
`RegisterAddIn.exe` by hand:

```powershell
.\deploy.ps1
```

This pops the **"Esri ArcGIS Add-In Installation Utility"** dialog (the
add-in isn't signed) — click **Install Add-In**. Not optional: skip it and
ArcGIS Pro never loads the DLL, even though the ribbon tab still renders
fine and looks like nothing's wrong. Restart ArcGIS Pro afterward and check
the **Forestry Toolkit** ribbon tab.

If the ribbon renders but nothing you click does anything, see
[CLAUDE.md](CLAUDE.md) (developer notes, also read by AI coding assistants) for
the `.esriAddinX` zip layout gotcha and the `Config.daml` schema validation
snippet.

## Python backend

Runs under Pro's bundled conda env (`arcgispro-py3`) so `arcpy` is
available. For the Oil Palm Plantation profile, install its extra deps into
that same env:

```powershell
& "C:\Program Files\ArcGIS\Pro\bin\Python\envs\arcgispro-py3\python.exe" -m pip install onnxruntime pillow
```

Tests (run with Pro's bundled python):

```powershell
& "C:\Program Files\ArcGIS\Pro\bin\Python\envs\arcgispro-py3\python.exe" backend\test_detect.py
& "C:\Program Files\ArcGIS\Pro\bin\Python\envs\arcgispro-py3\python.exe" backend\test_pipeline_e2e.py
& "C:\Program Files\ArcGIS\Pro\bin\Python\envs\arcgispro-py3\python.exe" backend\test_land_clearing_e2e.py
& "C:\Program Files\ArcGIS\Pro\bin\Python\envs\arcgispro-py3\python.exe" backend\test_compare_detections_e2e.py
```

## Known limitations

**Tree Detection** works end-to-end (confirmed on a real 54150x36052px
drone orthophoto, 7,369 trees over ~660 ha, no crashes or memory issues),
but hasn't been accuracy-validated against ground truth. Visual checks
found real crowns missed, some crowns split into multiple points, and false
positives on cleared ground and blurred/stitching-seam regions. There are
partial mitigations (`exclude_cleared_ground`, `exclude_blurry`), but fixing
the split/missed-crown issue needs Sigma/threshold recalibration against
point-level tree-crown ground truth at 5cm/px resolution, which isn't
available right now. Treat its output as a rough first pass, not a number to
report without checking against the orthophoto.

**Land Clearing Detection** and **Road/Trail Extraction** have been checked
against real human-digitized ground truth and tuned accordingly — see
[docs/DEVLOG.md](docs/DEVLOG.md) for the numbers.

## Contributing

Bug reports and pull requests are welcome via
[Issues](https://github.com/Ahmedseko/forestry-toolkit/issues). Useful context
to include: ArcGIS Pro version, the feature you were using, and (for detection
problems) the raster's pixel size. [docs/DEVLOG.md](docs/DEVLOG.md) records what
has already been tried for accuracy tuning, so check it before re-attempting a
parameter sweep.

Detection quality is limited mainly by ground truth, not code: point-level
tree-crown labels at ~5 cm/px, and digitized road/clearing polygons from other
sites, are the most valuable contributions.

## Support the Project

Forestry Toolkit is free and open source, and it is developed and maintained
by one person. If it saves you time, or you would like to see it keep
improving, you can support the work through
[GitHub Sponsors](https://github.com/sponsors/Ahmedseko). Sponsorship is
entirely optional; issues, feedback and ground-truth data (see
[Contributing](#contributing)) are just as valuable.

Sponsorship helps cover:

- Open-source development and maintenance.
- GIS and GeoAI research.
- Software testing and documentation.
- Development hardware and infrastructure.
- Cross-platform development and testing.

<div align="center">

[![Sponsor on GitHub](https://img.shields.io/badge/%E2%99%A5_Sponsor_on_GitHub-db61a2?style=for-the-badge)](https://github.com/sponsors/Ahmedseko)

</div>

<!-- Sponsor appreciation: when there are sponsors who agree to be listed,
     add a "### Thank you" heading here with a plain list of names/links.
     Leave this comment in place until then so nothing empty is rendered. -->

## License

The code in this repository is released under the [MIT License](LICENSE),
© 2026 Ahmed Seko. That includes the Python detection code in `backend/`,
which is ported from the author's own QGIS plugin, LandTree Analyzer.

The MIT License does **not** cover everything bundled in the repo:

- `backend/sawit_detector.onnx` (the oil palm model) is a YOLOv8n model
  trained with Ultralytics' framework, so it is treated as **AGPL-3.0**, not
  MIT. Its training images are CC BY 4.0 (attribution in the notices file).
- `backend/road_unet.onnx` was trained on the Massachusetts Roads Dataset,
  whose terms apply to the weights.
- The Tesseract language data is Apache-2.0.

See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for details before
redistributing or using this commercially.
