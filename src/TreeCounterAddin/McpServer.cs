using ArcGIS.Core.CIM;
using ArcGIS.Desktop.Core;
using ArcGIS.Desktop.Framework.Threading.Tasks;
using ArcGIS.Desktop.Mapping;
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Threading;
using System.Threading.Tasks;

namespace TreeCounterAddin
{
    // Minimal MCP server (Streamable HTTP transport, plain JSON replies - no SSE) living
    // inside ArcGIS Pro's own process, so tools can reach MapView/QueuedTask directly
    // instead of needing a separate bridge process. Exposes the three Analyze features
    // (tree detection, land clearing, road extraction) plus list_layers, each using the
    // dockpane's own default parameters and the same PythonBackendService calls.
    //
    // Security: binds 127.0.0.1 only, requires "Authorization: Bearer <token>" (token
    // generated once, kept in %LOCALAPPDATA%\LandTreeAnalyzer\mcp-token.txt) and rejects any
    // request carrying an Origin header (browsers always send one, MCP clients don't - blocks
    // DNS-rebinding from a web page). Deliberately no arbitrary-code/arcpy tool, and AI
    // Vision Validation (API key) is not exposed here.
    //
    // ponytail: one analysis at a time, no progress notifications or client-disconnect
    // cancellation (a long run just holds the HTTP request open). Add SSE progress/cancel
    // if that becomes painful.
    internal static class McpServer
    {
        private const int Port = 8765;

        private static readonly string TokenPath = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            "LandTreeAnalyzer", "mcp-token.txt");

        private static HttpListener _listener;
        private static byte[] _tokenBytes;
        private static readonly SemaphoreSlim Busy = new(1, 1);

        public static bool IsRunning => _listener?.IsListening == true;
        public static volatile bool Paused;
        public static DateTime StartedAt = DateTime.Now;

        public static void Start()
        {
            try
            {
                Directory.CreateDirectory(Path.GetDirectoryName(TokenPath));
                var token = File.Exists(TokenPath) ? File.ReadAllText(TokenPath).Trim() : "";
                if (token.Length < 32)
                {
                    token = Convert.ToHexString(RandomNumberGenerator.GetBytes(32)).ToLowerInvariant();
                    File.WriteAllText(TokenPath, token);
                }
                _tokenBytes = Encoding.UTF8.GetBytes($"Bearer {token}");

                _listener = new HttpListener();
                _listener.Prefixes.Add($"http://127.0.0.1:{Port}/mcp/");
                _listener.Start();
                StartedAt = DateTime.Now;
                _ = Task.Run(AcceptLoopAsync);
            }
            catch (Exception ex)
            {
                // Port taken by another process, etc. - the rest of the add-in must still load.
                System.Diagnostics.Debug.WriteLine($"MCP server not started: {ex.Message}");
            }
        }

        public static void Stop()
        {
            try { _listener?.Close(); } catch { /* shutting down */ }
        }

        private static async Task AcceptLoopAsync()
        {
            while (_listener is { IsListening: true })
            {
                HttpListenerContext ctx;
                try { ctx = await _listener.GetContextAsync(); }
                catch { return; } // listener closed
                _ = Task.Run(() => HandleAsync(ctx));
            }
        }

        private static async Task HandleAsync(HttpListenerContext ctx)
        {
            var req = ctx.Request;
            var res = ctx.Response;
            try
            {
                var auth = Encoding.UTF8.GetBytes(req.Headers["Authorization"] ?? "");
                if (req.Headers["Origin"] != null || !CryptographicOperations.FixedTimeEquals(auth, _tokenBytes))
                {
                    await WriteAsync(res, 403);
                    return;
                }
                if (req.HttpMethod != "POST")
                {
                    await WriteAsync(res, 405);
                    return;
                }

                using var doc = JsonDocument.Parse(await new StreamReader(req.InputStream, Encoding.UTF8).ReadToEndAsync());
                var root = doc.RootElement;
                var method = root.GetProperty("method").GetString();

                if (!root.TryGetProperty("id", out var id)) // notification, e.g. notifications/initialized
                {
                    await WriteAsync(res, 202);
                    return;
                }

                object result;
                switch (method)
                {
                    case "initialize":
                        var version = root.TryGetProperty("params", out var ip) && ip.TryGetProperty("protocolVersion", out var pv)
                            ? pv.GetString() : "2025-03-26";
                        result = new
                        {
                            protocolVersion = version,
                            capabilities = new { tools = new { } },
                            serverInfo = new { name = "forestry-toolkit", version = "0.1.0" },
                        };
                        break;
                    case "ping":
                        result = new { };
                        break;
                    case "tools/list":
                        result = new { tools = JsonNode.Parse(ToolsJson) };
                        break;
                    case "tools/call":
                        result = await CallToolAsync(root.GetProperty("params"));
                        break;
                    default:
                        await WriteAsync(res, 200, JsonSerializer.Serialize(new
                        {
                            jsonrpc = "2.0", id,
                            error = new { code = -32601, message = $"Method not found: {method}" },
                        }));
                        return;
                }
                await WriteAsync(res, 200, JsonSerializer.Serialize(new { jsonrpc = "2.0", id, result }));
            }
            catch (Exception ex)
            {
                try { await WriteAsync(res, 400, JsonSerializer.Serialize(new { error = ex.Message })); }
                catch { /* client went away */ }
            }
        }

        private static async Task WriteAsync(HttpListenerResponse res, int status, string body = null)
        {
            res.StatusCode = status;
            if (body != null)
            {
                var bytes = Encoding.UTF8.GetBytes(body);
                res.ContentType = "application/json";
                res.ContentLength64 = bytes.Length;
                await res.OutputStream.WriteAsync(bytes);
            }
            res.Close();
        }

        // ---- tools ----

        private const string ToolsJson = """
        [
          {"name":"list_layers","description":"List the layers of the active ArcGIS Pro map (name, type, source path). Use it to find valid raster_layer / exclude_area_layer names.","inputSchema":{"type":"object","properties":{}}},
          {"name":"detect_trees","description":"Detect and count trees in an orthophoto raster layer. Result is added to the map as a point layer. Runs for minutes on large rasters.","inputSchema":{"type":"object","properties":{"raster_layer":{"type":"string","description":"Name of an RGB raster layer in the active map."},"profile":{"type":"string","enum":["Oil Palm Plantation","Natural Forest"],"description":"Default: Oil Palm Plantation."},"exclude_area_layer":{"type":"string","description":"Optional polygon layer whose area is excluded."},"exclude_cleared":{"type":"boolean","description":"Drop detections on cleared/bare ground (default true, roughly doubles run time)."}},"required":["raster_layer"]}},
          {"name":"detect_land_clearing","description":"Find cleared/bare-ground areas in an orthophoto raster layer. Result is added to the map as a polygon layer.","inputSchema":{"type":"object","properties":{"raster_layer":{"type":"string","description":"Name of an RGB raster layer in the active map."},"min_area_ha":{"type":"number","description":"Minimum polygon area in hectares (default 0.01)."},"exclude_area_layer":{"type":"string","description":"Optional polygon layer whose area is excluded."}},"required":["raster_layer"]}},
          {"name":"extract_roads","description":"Extract road/trail centerlines from an orthophoto raster layer. Result is added to the map as a line layer.","inputSchema":{"type":"object","properties":{"raster_layer":{"type":"string","description":"Name of an RGB raster layer in the active map."},"min_dangle_m":{"type":"number","description":"Drop dangling stubs shorter than this, in metres (default 5)."},"max_width_m":{"type":"number","description":"0 = off (default). Per-site knob to cut quarry/stockpile pockets."}},"required":["raster_layer"]}},
          {"name":"pdf_add_to_map","description":"Step 1 of PDF digitizing. Renders a PDF page (e.g. a scanned survey) to a PNG, calibrates pixel->ground units and adds it to the map as a raster. All later pixel coordinates are in this render's pixel space (top-left origin, x right, y down). Calibrate with ONE of: control_points (best - >=3 pixels whose ground coordinates are known exactly, e.g. parcel corners from digitize_cogo; an affine fit absorbs the scanner's scale/skew/rotation and returns residuals), units_per_inch (e.g. 40 for '1 inch = 40 ft' on a true-size page; assumes plan north is page-up, ground y grows upward from the bottom-left corner), or scale_p1 + scale_p2 + scale_distance (two pixels a known distance apart, e.g. the ends of the graphic scale bar - use after pdf_view).","inputSchema":{"type":"object","properties":{"pdf_path":{"type":"string"},"page":{"type":"integer","description":"1-based, default 1."},"rev":{"type":"string","description":"Optional name of a calibration; several can coexist per page. Pass the same rev to every later call."},"dpi":{"type":"number","description":"Render resolution, default 100. Pixel coords depend on it, keep it for the whole job."},"control_points":{"type":"array","items":{"type":"object","properties":{"px":{"type":"array","items":{"type":"number"}},"ground":{"type":"array","items":{"type":"number"}}},"required":["px","ground"]},"description":"[{px:[x,y], ground:[X,Y]}, ...]"},"units_per_inch":{"type":"number","description":"Ground units per page inch, e.g. 40."},"scale_p1":{"type":"array","items":{"type":"number"}},"scale_p2":{"type":"array","items":{"type":"number"}},"scale_distance":{"type":"number"},"crs_wkid":{"type":"integer","description":"Coordinate system of the ground units (e.g. 2261 = NAD83 NY Central ftUS). Omit for an unreferenced local drawing."},"origin":{"type":"array","items":{"type":"number"},"description":"Ground [x,y] of the page's bottom-left corner (units_per_inch / scale mode only). Default [0,0]."}},"required":["pdf_path"]}},
          {"name":"pdf_view","description":"Returns a PNG of the calibrated PDF page (or a crop of it) with a labelled pixel grid so you can read pixel coordinates and small text. Crops are zoomed up to 4x; zoom in on dimensions/labels before reading them. With overlay, existing feature classes of the project geodatabase are drawn on the scan, so a trace can be checked against the drawing. Run pdf_add_to_map first.","inputSchema":{"type":"object","properties":{"pdf_path":{"type":"string"},"page":{"type":"integer","description":"1-based, default 1."},"rev":{"type":"string","description":"Optional name of a calibration; several can coexist per page. Pass the same rev to every later call."},"crop":{"type":"array","items":{"type":"number"},"description":"[x0,y0,x1,y1] in full-page pixels; omit for the whole page."},"grid":{"type":"integer","description":"Grid spacing in full-page pixels, default 100 (20-50 when zoomed in; 0 = no grid)."},"max_side":{"type":"integer","description":"Longest output side in px, default 1600."},"overlay":{"type":"array","items":{"type":"string"},"description":"Feature class names to draw over the scan, e.g. [\"SV_Parcel\",\"SV_Buildings\"]."}},"required":["pdf_path"]}},
          {"name":"digitize_features","description":"Trace features from the calibrated PDF into a feature class (created in the project's default geodatabase and added to the map; appended to if it already exists). Vertices are page pixel coordinates [px,py] read from pdf_view. Use one layer per feature type. With snap:true you only need rough vertices (a few px off): each segment is fitted to the ink actually drawn on the scan and corners become line intersections, so accuracy is sub-pixel; the result lists snap_warnings for features that moved far or could not be fitted. For property boundaries with printed bearings/distances prefer digitize_cogo - it is exact. Pass every attribute name in `fields` on the FIRST call for a layer: adding a field later fails once the layer is open in Pro.","inputSchema":{"type":"object","properties":{"pdf_path":{"type":"string"},"page":{"type":"integer","description":"1-based, default 1."},"rev":{"type":"string","description":"Optional name of a calibration; several can coexist per page. Pass the same rev to every later call."},"layer_name":{"type":"string","description":"Feature class / layer name, letters-digits-underscore."},"geometry":{"type":"string","enum":["point","line","polygon"]},"features":{"type":"array","items":{"type":"object","properties":{"points":{"type":"array","items":{"type":"array","items":{"type":"number"}},"description":"[[px,py],...]; 1 point for point, >=2 for line, >=3 for polygon."},"attributes":{"type":"object","description":"Attribute values, e.g. {\"label\":\"HOUSE\"}."},"snap":{"type":"boolean","description":"false to skip snapping for this feature (tiny shapes that would latch onto a neighbour)."}},"required":["points"]}},"snap":{"type":"boolean","description":"Snap rough vertices onto the drawn linework / dot centres."},"snap_search":{"type":"number","description":"Search distance in px across each segment, default 5."},"snap_thr":{"type":"number","description":"Ink darkness threshold 0-255, default 60; use 12-25 for faint grey lines."},"replace":{"type":"boolean","description":"Empty the class (rows only) before writing."},"fields":{"type":"array","items":{"type":"string"},"description":"All attribute field names to create (first call)."},"field_types":{"type":"object","description":"{name: TEXT|DOUBLE|LONG}; default TEXT."},"field_lengths":{"type":"object","description":"{name: length} for TEXT fields, default 255."},"ground_coords":{"type":"boolean","description":"Points are already ground coordinates, not pixels."}},"required":["pdf_path","layer_name","geometry","features"]}},
          {"name":"digitize_cogo","description":"Build a boundary from surveyor bearing/distance calls (COGO) - exact, unlike tracing. Starts at start_px (a pixel you read off the scan) or start (ground x,y), walks each leg, and for polygons reports misclosure, precision and area so you can check them against the plan (printed acreage, 'closure' notes). Bearings look like S 88°16'11\" E; distances are in the plan's ground units. Creates/appends a feature class like digitize_features. Polygons are closed automatically. Use start (ground) when the page is calibrated from these corners.","inputSchema":{"type":"object","properties":{"pdf_path":{"type":"string"},"page":{"type":"integer","description":"1-based, default 1."},"rev":{"type":"string","description":"Optional name of a calibration; several can coexist per page. Pass the same rev to every later call."},"layer_name":{"type":"string"},"geometry":{"type":"string","enum":["line","polygon"]},"start_px":{"type":"array","items":{"type":"number"},"description":"[px,py] starting corner."},"start":{"type":"array","items":{"type":"number"},"description":"Ground [x,y] starting corner (alternative to start_px)."},"legs":{"type":"array","items":{"type":"object","properties":{"bearing":{"type":"string"},"distance":{"type":"number"}},"required":["bearing","distance"]}},"attributes":{"type":"object"},"replace":{"type":"boolean"},"fields":{"type":"array","items":{"type":"string"}},"field_types":{"type":"object"},"field_lengths":{"type":"object"}},"required":["pdf_path","layer_name","geometry","legs"]}},
          {"name":"scan_prepare","description":"START of the accurate scan-digitizing workflow (use this instead of pdf_* / digitize_* for scanned plans). Reads the PDF's embedded scan at its NATIVE resolution (no downscaling), extracts ink, thins it to a skeleton, builds a planar graph with one SHARED vertex table and fits every straight edge to the grayscale (sub-pixel). Output: numbered faces (closed regions) and edges, so you never type coordinates - you only choose ids. Takes 1-3 minutes: it returns immediately; poll scan_status until state=done. Typical flow: scan_prepare -> scan_status -> scan_view/scan_list -> scan_assign (faces/edges -> layers) -> scan_calibrate -> scan_edit(regularize/bridges) -> scan_qa -> scan_commit.","inputSchema":{"type":"object","properties":{"pdf_path":{"type":"string"},"page":{"type":"integer"},"dpi":{"type":"integer","description":"Only used when the page has no embedded image (render dpi). Default 300."},"comp_min_len":{"type":"number","description":"Ignore ink components shorter than this many px of line (text, noise). Default 250."}},"required":["pdf_path"]}},
          {"name":"scan_status","description":"Progress of scan_prepare (state running|done|failed, message, elapsed seconds and, when done, the result summary).","inputSchema":{"type":"object","properties":{"pdf_path":{"type":"string"},"page":{"type":"integer"},"session":{"type":"string","description":"Session name returned by scan_prepare (default: derived from pdf_path + page)."}},"required":[]}},
          {"name":"scan_view","description":"PNG of the scan (or a crop) with the model drawn on top: numbered faces (id at their label point; coloured when already assigned to a layer), numbered edges (e<id>), vertices (v<id>: green=junction, red=free end) and dangling stubs. Use crop [x0,y0,x1,y1] in NATIVE pixels to zoom (up to 8x) - read ids from the picture, never coordinates. show: any of faces, edges, nodes, dangles, labels.","inputSchema":{"type":"object","properties":{"session":{"type":"string","description":"Session name returned by scan_prepare (default: derived from pdf_path + page)."},"pdf_path":{"type":"string"},"page":{"type":"integer"},"crop":{"type":"array","items":{"type":"number"}},"show":{"type":"array","items":{"type":"string"}},"zoom":{"type":"number"},"max_side":{"type":"integer"},"faces":{"type":"array","items":{"type":"integer"}},"edges":{"type":"array","items":{"type":"integer"}},"highlight":{"type":"array","items":{"type":"integer"}},"min_label_area":{"type":"number","description":"Hide face ids for faces smaller than this many px2 (default 120)."}},"required":[]}},
          {"name":"scan_list","description":"Table of faces (area, centroid, neighbours, current label) or edges (length, centre, label), largest first; optional bbox [x0,y0,x1,y1] in native px and min_area. Areas/lengths are also given in ground units once the sheet is calibrated.","inputSchema":{"type":"object","properties":{"session":{"type":"string","description":"Session name returned by scan_prepare (default: derived from pdf_path + page)."},"pdf_path":{"type":"string"},"page":{"type":"integer"},"kind":{"type":"string","enum":["faces","edges"]},"bbox":{"type":"array","items":{"type":"number"}},"min_area":{"type":"number"},"limit":{"type":"integer"}},"required":[]}},
          {"name":"scan_assign","description":"Give faces / edges / points to a layer by id. items: [{layer, faces:[ids], dissolve:true -> the faces become ONE polygon (e.g. all treads of a staircase, or a house plus an interior cell), dissolve:false -> one feature per face; attributes:{...}}, {layer, edges:[ids], join:true, attributes}, {layer, points:[[x,y]], snap_symbol:true -> snaps to the centre of a circle symbol drawn near the point}]. Neighbouring faces share exact vertices, so assigned polygons can never overlap or leave gaps. Reassigning replaces the previous label.","inputSchema":{"type":"object","properties":{"session":{"type":"string","description":"Session name returned by scan_prepare (default: derived from pdf_path + page)."},"pdf_path":{"type":"string"},"page":{"type":"integer"},"items":{"type":"array","items":{"type":"object"}}},"required":["items"]}},
          {"name":"scan_edit","description":"Constrained edits (you pass ids, the engine computes geometry). op = bridges: close breaks - mode 'suggest' lists candidates (a free end that continues straight into another free end or into a line it points at; gap in px, ink_fraction under the gap), mode 'apply' adds them all (max_gap px default 24, max_angle deg default 12, min_ink 0-1); remove_edges {edges:[ids]}: delete noise/leader lines; add_edge {points:[[x,y]|{vertex:id}]}: add a missing line; regularize {faces:[ids], tol_deg:4.5, max_move:3}: make edges that are within tol of the building axis EXACTLY parallel/perpendicular by moving shared vertices minimally (each connected cluster, e.g. a house with its porch and steps, gets its own axis; refused if it would move a vertex more than max_move px); unassign {faces|edges|layer}. After remove_edges/add_edge/bridges faces are rebuilt and labels carried over by overlap.","inputSchema":{"type":"object","properties":{"op":{"type":"string","enum":["bridges","remove_edges","add_edge","regularize","unassign"]},"session":{"type":"string","description":"Session name returned by scan_prepare (default: derived from pdf_path + page)."},"pdf_path":{"type":"string"},"page":{"type":"integer"},"mode":{"type":"string"},"max_gap":{"type":"number"},"max_angle":{"type":"number"},"min_ink":{"type":"number"},"edges":{"type":"array","items":{"type":"integer"}},"faces":{"type":"array","items":{"type":"integer"}},"points":{"type":"array","items":{}},"tol_deg":{"type":"number"},"max_move":{"type":"number"},"axis_deg":{"type":"number"},"layer":{"type":"string"}},"required":["op"]}},
          {"name":"scan_cogo","description":"Run printed bearing/distance calls from a start point: returns the traverse vertices (ground coordinates), misclosure, precision and area (compare with the plan's printed acreage). Bearings like S 88°16'11\" E. Use the result as ground coordinates for scan_calibrate.","inputSchema":{"type":"object","properties":{"start":{"type":"array","items":{"type":"number"}},"legs":{"type":"array","items":{"type":"object","properties":{"bearing":{"type":"string"},"distance":{"type":"number"}},"required":["bearing","distance"]}}},"required":["start","legs"]}},
          {"name":"scan_calibrate","description":"Fit the pixel -> ground transform (affine). Best: pairs [{vertex:<id of a well-defined corner seen in scan_view>, ground:[X,Y]}] with >=3 corners whose ground coordinates come from scan_cogo (reports residuals in ground units - expect a few hundredths of a foot); or cogo_vertices (one vertex id per leg, traverse order) + start + legs; or scale {units_per_inch, origin} when nothing better exists. crs_wkid sets the output coordinate system (EPSG).","inputSchema":{"type":"object","properties":{"session":{"type":"string","description":"Session name returned by scan_prepare (default: derived from pdf_path + page)."},"pdf_path":{"type":"string"},"page":{"type":"integer"},"pairs":{"type":"array","items":{"type":"object"}},"cogo_vertices":{"type":"array","items":{"type":"integer"}},"start":{"type":"array","items":{"type":"number"}},"legs":{"type":"array","items":{"type":"object"}},"scale":{"type":"object"},"crs_wkid":{"type":"integer"}},"required":[]}},
          {"name":"scan_qa","description":"Objective quality report - run it BEFORE scan_commit and fix what it lists. For the assigned geometry: overlap/validity per layer, stroke-centre offset of every boundary segment against the drawn ink (px; flagged if >1.2 px or scattered), near-miss/gap ends (a free end 0.05-6 px from a line it does not touch), unlabelled big faces; optional uncovered=true lists strokes of the drawing that nothing explains yet. ok=true only when there are no overlaps, no flagged edges and no near-miss ends.","inputSchema":{"type":"object","properties":{"session":{"type":"string","description":"Session name returned by scan_prepare (default: derived from pdf_path + page)."},"pdf_path":{"type":"string"},"page":{"type":"integer"},"offset_tol":{"type":"number"},"near_tol":{"type":"number"},"uncovered":{"type":"boolean"}},"required":[]}},
          {"name":"scan_commit","description":"Write the assigned layers to a file geodatabase (default: the project's default geodatabase) in ground coordinates and add them to the active map. Faces become polygons (dissolved per item), edges polylines, points points; attributes become text fields (field_types maps name -> DOUBLE|LONG). Reads every layer back and reports expected vs stored area. Requires scan_calibrate.","inputSchema":{"type":"object","properties":{"session":{"type":"string","description":"Session name returned by scan_prepare (default: derived from pdf_path + page)."},"pdf_path":{"type":"string"},"page":{"type":"integer"},"out_gdb":{"type":"string"},"layers":{"type":"array","items":{"type":"string"}},"replace":{"type":"boolean"},"field_types":{"type":"object"}},"required":[]}},
          {"name":"scan_ocr","description":"Read text from a crop of the scan with Tesseract (crop [x0,y0,x1,y1] native px, rotate degrees to make the text horizontal, psm 7 = one line). Returns the raw text; for bearings also the parsed azimuth. Always check the returned crop picture before trusting digits - never feed unverified OCR into COGO.","inputSchema":{"type":"object","properties":{"session":{"type":"string","description":"Session name returned by scan_prepare (default: derived from pdf_path + page)."},"pdf_path":{"type":"string"},"page":{"type":"integer"},"crop":{"type":"array","items":{"type":"number"}},"rotate":{"type":"number"},"psm":{"type":"integer"},"whitelist":{"type":"string"},"scale":{"type":"number"}},"required":["crop"]}},
          {"name":"run_geoprocessing","description":"Run ANY ArcGIS Pro geoprocessing tool by name, gated by a permission policy (see gp_policy). tool: 'analysis.Buffer' or 'Buffer_analysis'. args: the tool's parameters in order, as strings exactly as in arcpy (layer name or full path, output path, '5 Meters', ...); a list parameter can be an array. Tiers: READ tools run freely; WRITE tools run only when every output is a NEW dataset inside the project (a bare name = project default geodatabase) - they never overwrite; IN-PLACE tools (add field, calculate field, append ...) run only on data that lives inside the project's folders; DELETE/TRUNCATE/overwrite and any tool not in the policy are refused. Use dry_run:true first to see what would be written or modified. Results are added to the map unless add_to_map:false. Every call is logged.","inputSchema":{"type":"object","properties":{"tool":{"type":"string"},"args":{"type":"array","items":{}},"dry_run":{"type":"boolean"},"add_to_map":{"type":"boolean"}},"required":["tool"]}},
          {"name":"gp_policy","description":"Show the geoprocessing permission policy: allowed folders, and which tools are read / write / in-place / never allowed. search filters by tool name. The policy file and the audit log paths are included.","inputSchema":{"type":"object","properties":{"search":{"type":"string"}},"required":[]}},
          {"name":"gp_search","description":"Find geoprocessing tools among all ~2000 installed in ArcGIS Pro. query: words that must appear in the tool name, usage or a parameter name (e.g. 'buffer', 'raster slope'); toolbox: alias such as analysis, management, conversion, sa, 3d, ia, cartography; tier: read|write|inplace|review|dangerous (which ones the MCP may run). Returns the exact name and the usage line.","inputSchema":{"type":"object","properties":{"query":{"type":"string"},"toolbox":{"type":"string"},"tier":{"type":"string"},"limit":{"type":"integer"}},"required":[]}},
          {"name":"gp_tool_info","description":"Full description of ONE geoprocessing tool: every parameter in order (index, name, direction, required/optional, data types), its permission tier and why, and which parameters are its outputs / the dataset it modifies. Use it before run_geoprocessing to get the argument order right.","inputSchema":{"type":"object","properties":{"tool":{"type":"string"}},"required":["tool"]}},
          {"name":"ribbon_tabs","description":"List ArcGIS Pro ribbon tabs (id, caption, module, number of groups and commands), largest first. query filters by id or caption. The catalog covers every tab Pro defines, including contextual tabs (Format, Feature Layer, Raster Layer, Georeference ...).","inputSchema":{"type":"object","properties":{"query":{"type":"string"}},"required":[]}},
          {"name":"ribbon_search","description":"Search every ribbon command (buttons, tools, menus, galleries, combo boxes ...) by words in its id, caption or tooltip; optional tab / group / kind (button|tool|menu|gallery|splitButton|comboBox|checkBox ...) filters. may_run tells whether the MCP may execute it under the current policy.","inputSchema":{"type":"object","properties":{"query":{"type":"string"},"tab":{"type":"string"},"group":{"type":"string"},"kind":{"type":"string"},"limit":{"type":"integer"}},"required":[]}},
          {"name":"ribbon_info","description":"Details of one ribbon command by id: caption, tooltip, tab and group, whether it may run, and its live state in Pro right now (enabled / checked / why disabled).","inputSchema":{"type":"object","properties":{"id":{"type":"string"}},"required":["id"]}},
          {"name":"ribbon_run","description":"Execute a ribbon command by id (action 'run', default), activate a ribbon tab (action 'activate_tab', id = tab id) or make a map tool current (kind tool). Policy: map and layout commands run; anything that can change data or project state needs an explicit allow in the policy file; delete/close/discard/publish style commands never run. dry_run:true checks only.","inputSchema":{"type":"object","properties":{"id":{"type":"string"},"action":{"type":"string","enum":["run","activate_tab","set_tool"]},"dry_run":{"type":"boolean"}},"required":["id"]}},
          {"name":"project_info","description":"The open ArcGIS Pro project: name, path, home folder, default geodatabase, maps, layouts, active map and its coordinate system, unsaved changes.","inputSchema":{"type":"object","properties":{},"required":[]}},
          {"name":"map_list","description":"Maps in the project and the active one.","inputSchema":{"type":"object","properties":{},"required":[]}},
          {"name":"map_open","description":"Open a map of the project in a map view (makes it active).","inputSchema":{"type":"object","properties":{"name":{"type":"string"}},"required":["name"]}},
          {"name":"map_extent","description":"Current map view extent, spatial reference and scale.","inputSchema":{"type":"object","properties":{},"required":[]}},
          {"name":"map_zoom","description":"Zoom the active map: to a layer (layer, selected_only), to a point (x, y, wkid default 4326, scale), or to an extent (xmin, ymin, xmax, ymax, wkid).","inputSchema":{"type":"object","properties":{"layer":{"type":"string","description":"Exact layer name in the active map (see list_layers)."},"selected_only":{"type":"boolean"},"x":{"type":"number"},"y":{"type":"number"},"wkid":{"type":"integer"},"scale":{"type":"number"},"xmin":{"type":"number"},"ymin":{"type":"number"},"xmax":{"type":"number"},"ymax":{"type":"number"}},"required":[]}},
          {"name":"layer_info","description":"Details of a layer: type, visibility, geometry type, coordinate system, source path, feature count, fields (name, alias, type, length), extent, definition query, selected count.","inputSchema":{"type":"object","properties":{"layer":{"type":"string","description":"Exact layer name in the active map (see list_layers)."}},"required":["layer"]}},
          {"name":"layer_visibility","description":"Show or hide a layer.","inputSchema":{"type":"object","properties":{"layer":{"type":"string","description":"Exact layer name in the active map (see list_layers)."},"visible":{"type":"boolean"}},"required":["layer","visible"]}},
          {"name":"layer_add","description":"Add a dataset (shapefile, feature class path, raster, .lyrx, service url) to the active map. Only adds a map entry; reads no more than the data source itself.","inputSchema":{"type":"object","properties":{"path":{"type":"string"},"name":{"type":"string"}},"required":["path"]}},
          {"name":"layer_remove","description":"Remove a layer from the active map. Only the map entry goes; the data source is never touched.","inputSchema":{"type":"object","properties":{"layer":{"type":"string","description":"Exact layer name in the active map (see list_layers)."}},"required":["layer"]}},
          {"name":"layer_definition_query","description":"Set (or clear, with an empty where) the definition query of a feature layer - a display filter, not an edit.","inputSchema":{"type":"object","properties":{"layer":{"type":"string","description":"Exact layer name in the active map (see list_layers)."},"where":{"type":"string"}},"required":["layer"]}},
          {"name":"layer_select","description":"Select features of a layer by attribute (SQL where clause). method: new|add|remove|subset|xor. Returns the selected count.","inputSchema":{"type":"object","properties":{"layer":{"type":"string","description":"Exact layer name in the active map (see list_layers)."},"where":{"type":"string"},"method":{"type":"string"}},"required":["layer"]}},
          {"name":"selection_clear","description":"Clear all selections in the active map.","inputSchema":{"type":"object","properties":{},"required":[]}},
          {"name":"layer_style","description":"Change how a feature layer is drawn. mode 'simple' (default): color ('#RRGGBB' or 'r,g,b[,a]'), outline_color, size (points), width (lines/outlines), opacity 0-100, fill:'none' for hollow polygons; mode 'unique': unique-value renderer on field; or lyrx_path: copy the symbology of a .lyrx file.","inputSchema":{"type":"object","properties":{"layer":{"type":"string","description":"Exact layer name in the active map (see list_layers)."},"mode":{"type":"string"},"color":{"type":"string"},"outline_color":{"type":"string"},"size":{"type":"number"},"width":{"type":"number"},"opacity":{"type":"number"},"fill":{"type":"string"},"field":{"type":"string"},"lyrx_path":{"type":"string"}},"required":["layer"]}},
          {"name":"layer_labels","description":"Turn labels on (with field and optional size) or off for a feature layer.","inputSchema":{"type":"object","properties":{"layer":{"type":"string","description":"Exact layer name in the active map (see list_layers)."},"field":{"type":"string"},"enabled":{"type":"boolean"},"size":{"type":"number"}},"required":["layer"]}},
          {"name":"layer_features","description":"Read attribute rows of a feature layer (no geometry): where, fields (default first 20), limit (default 20, max 500). Returns the object id too.","inputSchema":{"type":"object","properties":{"layer":{"type":"string","description":"Exact layer name in the active map (see list_layers)."},"where":{"type":"string"},"fields":{"type":"array","items":{"type":"string"}},"limit":{"type":"integer"}},"required":["layer"]}},
          {"name":"field_statistics","description":"Count, nulls, unique values, min / max / sum / mean (numeric) and the most frequent values of one field, optionally filtered by a where clause.","inputSchema":{"type":"object","properties":{"layer":{"type":"string","description":"Exact layer name in the active map (see list_layers)."},"field":{"type":"string"},"where":{"type":"string"}},"required":["layer","field"]}},
          {"name":"bookmark_list","description":"Bookmarks of the active map.","inputSchema":{"type":"object","properties":{},"required":[]}},
          {"name":"bookmark_add","description":"Create a bookmark of the current map view.","inputSchema":{"type":"object","properties":{"name":{"type":"string"}},"required":["name"]}},
          {"name":"bookmark_remove","description":"Delete a bookmark from the active map. Asks for your approval in the Asisten MCP panel.","inputSchema":{"type":"object","properties":{"name":{"type":"string"}},"required":["name"]}},
          {"name":"bookmark_apply","description":"Zoom to a bookmark.","inputSchema":{"type":"object","properties":{"name":{"type":"string"}},"required":["name"]}},
          {"name":"layout_list","description":"Layouts in the project.","inputSchema":{"type":"object","properties":{},"required":[]}},
          {"name":"layout_export","description":"Export a layout to PDF, PNG or JPG. path must be a NEW file inside the project's folders (or another allowed folder); dpi default 200.","inputSchema":{"type":"object","properties":{"layout":{"type":"string"},"path":{"type":"string"},"format":{"type":"string","enum":["pdf","png","jpg"]},"dpi":{"type":"integer"}},"required":["layout","path"]}},
          {"name":"project_save","description":"Save the project.","inputSchema":{"type":"object","properties":{},"required":[]}},
          {"name":"edit_attributes","description":"Set attribute values on the features matching where, e.g. set {\"STATUS\":\"done\"}. Only layers whose data lives inside the project's folders. Dry run (reports how many features would change) unless apply:true; at most MaxEditedFeatures per call; saves edits unless save:false.","inputSchema":{"type":"object","properties":{"layer":{"type":"string","description":"Exact layer name in the active map (see list_layers)."},"where":{"type":"string"},"set":{"type":"object"},"apply":{"type":"boolean","description":"Edits are a dry run (they only report what would change) unless apply:true."},"save":{"type":"boolean"}},"required":["layer","where","set"]}},
          {"name":"edit_add_features","description":"Add features to a layer inside the project: features [{geometry:{type:'point|polyline|polygon', coordinates: [x,y] | [[x,y],...] | [[[x,y],...],...] (rings)}, attributes:{...}}]; wkid = coordinate system of the coordinates (default: the layer's). Dry run unless apply:true.","inputSchema":{"type":"object","properties":{"layer":{"type":"string","description":"Exact layer name in the active map (see list_layers)."},"features":{"type":"array","items":{"type":"object"}},"wkid":{"type":"integer"},"apply":{"type":"boolean","description":"Edits are a dry run (they only report what would change) unless apply:true."},"save":{"type":"boolean"}},"required":["layer","features"]}},
          {"name":"edit_delete_features","description":"Delete the features matching where. DISABLED by default (policy AllowDestructiveEdits); when enabled still a dry run unless apply:true.","inputSchema":{"type":"object","properties":{"layer":{"type":"string","description":"Exact layer name in the active map (see list_layers)."},"where":{"type":"string"},"apply":{"type":"boolean","description":"Edits are a dry run (they only report what would change) unless apply:true."},"save":{"type":"boolean"}},"required":["layer","where"]}}
        ]
        """;

        private static async Task<object> CallToolAsync(JsonElement p)
        {
            var nm = p.GetProperty("name").GetString();
            if (Paused)
                return new { content = new[] { new { type = "text", text = "MCP is paused by the user (Asisten MCP panel). Ask them to press Resume." } }, isError = true };
            var targs = p.TryGetProperty("arguments", out var aa) ? aa : default;
            var disp = nm;
            try
            {
                if (targs.ValueKind == JsonValueKind.Object)
                {
                    if (nm == "run_geoprocessing" && targs.TryGetProperty("tool", out var tt)) disp = tt.GetString();
                    else if (nm == "ribbon_run" && targs.TryGetProperty("id", out var ri)) disp = "ribbon: " + ri.GetString();
                }
            }
            catch { }
            var run = McpActivity.Begin(nm, disp, targs.ValueKind == JsonValueKind.Object ? targs.ToString() : "");
            McpActivity.Current.Value = run;
            _ = McpFollow.OnStartAsync(nm, targs);
            var res = await CallToolCoreAsync(p);
            McpActivity.End(run, res.GetType().GetProperty("isError")?.GetValue(res) is false);
            return res;
        }

        private static async Task<object> CallToolCoreAsync(JsonElement p)
        {
            var name = p.GetProperty("name").GetString();
            var args = p.TryGetProperty("arguments", out var a) ? a : default;
            try
            {
                ToolOutput o;
                if (name == "list_layers")
                {
                    o = await ListLayersAsync();
                }
                else if (name == "gp_search") { o = McpGp.Search(args); }
                else if (name == "gp_tool_info") { o = McpGp.Info(args); }
                else if (name == "ribbon_tabs") { o = McpRibbon.Tabs(args); }
                else if (name == "ribbon_search") { o = McpRibbon.Search(args); }
                else if (name == "ribbon_info") { o = await McpRibbon.InfoAsync(args); }
                else if (name == "ribbon_run") { o = await McpRibbon.RunAsync(args); }
                else if (Array.IndexOf(McpSdk.Names, name) >= 0)
                {
                    o = await McpSdk.TryAsync(name, args);
                }
                else if (name == "run_geoprocessing")
                {
                    o = await McpGp.RunAsync(args);
                }
                else if (name == "gp_policy")
                {
                    o = McpGp.Policy(args);
                }
                else if (name.StartsWith("scan_"))
                {
                    o = await ScanAsync(name, args);
                }
                else if (name.StartsWith("pdf_") || name.StartsWith("digitize_"))
                {
                    // quick calls, no need to serialise against a long analysis run
                    o = name switch
                    {
                        "pdf_add_to_map" => await PdfAddToMapAsync(args),
                        "pdf_view" => await PdfViewAsync(args),
                        "digitize_features" => await DigitizeAsync(args, "digitize"),
                        "digitize_cogo" => await DigitizeAsync(args, "cogo"),
                        _ => throw new ArgumentException($"Unknown tool: {name}"),
                    };
                }
                else
                {
                    if (!Busy.Wait(0))
                        throw new InvalidOperationException("Another analysis is already running - wait for it to finish.");
                    try
                    {
                        o = name switch
                        {
                            "detect_trees" => await DetectTreesAsync(args),
                            "detect_land_clearing" => await DetectLandClearingAsync(args),
                            "extract_roads" => await ExtractRoadsAsync(args),
                            _ => throw new ArgumentException($"Unknown tool: {name}"),
                        };
                    }
                    finally { Busy.Release(); }
                }
                var content = new List<object> { new { type = "text", text = o.Text } };
                if (o.ImagePath != null)
                    content.Add(new { type = "image", data = Convert.ToBase64String(await File.ReadAllBytesAsync(o.ImagePath)), mimeType = "image/png" });
                return new { content, isError = false };
            }
            catch (Exception ex)
            {
                return new { content = new[] { new { type = "text", text = ex.Message } }, isError = true };
            }
        }

        // A tool's reply: JSON/text, optionally with a PNG the client should look at.
        private readonly record struct ToolOutput(string Text, string ImagePath = null)
        {
            public static implicit operator ToolOutput(string text) => new(text);
        }

        private static string Str(JsonElement a, string key) =>
            a.ValueKind == JsonValueKind.Object && a.TryGetProperty(key, out var v) && v.ValueKind == JsonValueKind.String ? v.GetString() : null;

        private static double Num(JsonElement a, string key, double fallback) =>
            a.ValueKind == JsonValueKind.Object && a.TryGetProperty(key, out var v) && v.ValueKind == JsonValueKind.Number ? v.GetDouble() : fallback;

        private static bool Flag(JsonElement a, string key, bool fallback) =>
            a.ValueKind == JsonValueKind.Object && a.TryGetProperty(key, out var v) && v.ValueKind is JsonValueKind.True or JsonValueKind.False ? v.GetBoolean() : fallback;

        private static Map ActiveMap()
        {
            if (MapView.Active == null)
                throw new InvalidOperationException("No active map view - open a map in ArcGIS Pro first.");
            if (Project.Current == null)
                throw new InvalidOperationException("No open ArcGIS Pro project.");
            return MapView.Active.Map;
        }

        private static async Task<ToolOutput> ListLayersAsync()
        {
            var map = ActiveMap();
            var layers = await QueuedTask.Run(() => map.GetLayersAsFlattenedList().Select(l => new
            {
                name = l.Name,
                type = l.GetType().Name,
                visible = l.IsVisible,
                path = l switch
                {
                    RasterLayer r => r.GetPath()?.LocalPath,
                    FeatureLayer f => f.GetPath()?.LocalPath,
                    _ => null,
                },
            }).ToList());
            return JsonSerializer.Serialize(layers);
        }

        // Same lookup as the dockpane (first layer with that name; names aren't unique in a map).
        private static async Task<(Map Map, string Raster, string Exclude)> ResolveAsync(JsonElement a)
        {
            var map = ActiveMap();
            var rasterName = Str(a, "raster_layer") ?? throw new ArgumentException("raster_layer is required.");
            var excludeName = Str(a, "exclude_area_layer");
            var (raster, exclude) = await QueuedTask.Run(() =>
            {
                var layers = map.GetLayersAsFlattenedList();
                return (layers.OfType<RasterLayer>().FirstOrDefault(l => l.Name == rasterName)?.GetPath()?.LocalPath,
                        excludeName == null ? null
                            : layers.OfType<FeatureLayer>().FirstOrDefault(l => l.Name == excludeName)?.GetPath()?.LocalPath);
            });
            if (raster == null)
                throw new ArgumentException($"Raster layer '{rasterName}' not found in the active map - call list_layers.");
            if (excludeName != null && exclude == null)
                throw new ArgumentException($"Exclude layer '{excludeName}' not found in the active map - call list_layers.");
            return (map, raster, exclude);
        }

        private static Task AddResultAsync(Map map, string outputFc, string layerName, Func<CIMSymbol> symbol) =>
            QueuedTask.Run(() =>
            {
                if (LayerFactory.Instance.CreateLayer(new Uri(outputFc), map, layerName: layerName) is FeatureLayer layer)
                    layer.SetRenderer(new CIMSimpleRenderer { Symbol = symbol().MakeSymbolReference() });
            });


        // ---- scan_* tools: backend/scan_cli.py (scanvec) - graph-first digitizing of scanned plans ----
        private static readonly string[] ScanSimple = { "scan_status", "scan_view", "scan_list", "scan_assign", "scan_calibrate", "scan_cogo", "scan_qa", "scan_commit", "scan_ocr" };

        private static async Task<ToolOutput> ScanAsync(string name, JsonElement args)
        {
            var req = args.ValueKind == JsonValueKind.Object ? JsonNode.Parse(args.GetRawText()).AsObject() : new JsonObject();
            if (name == "scan_prepare")
            {
                req["cmd"] = "prepare";
                var proc = PythonBackendService.StartJsonScriptDetached("scan_cli.py", req);
                return JsonSerializer.Serialize(new { started = true, note = "poll scan_status until state=done (1-3 min)", pid = proc.Id });
            }
            string cmd = name == "scan_edit" ? Str(args, "op") ?? throw new ArgumentException("op is required") : name.Substring("scan_".Length);
            if (name == "scan_edit")
                req.Remove("op");
            req["cmd"] = cmd;
            if (cmd == "commit")
            {
                if (Str(args, "out_gdb") == null)
                    req["out_gdb"] = (Project.Current ?? throw new InvalidOperationException("No open ArcGIS Pro project.")).DefaultGeodatabasePath;
            }
            var r = await PythonBackendService.RunJsonScriptAsync("scan_cli.py", req);
            if (cmd == "commit")
            {
                var map = ActiveMap();
                var gdb = req["out_gdb"]!.GetValue<string>();
                var layers = r.EnumerateObject().Select(p => p.Name).ToList();
                await QueuedTask.Run(() =>
                {
                    var existing = new HashSet<string>(map.GetLayersAsFlattenedList().Select(l => l.Name));
                    foreach (var l in layers)
                        if (!existing.Contains(l))
                            LayerFactory.Instance.CreateLayer(new Uri(Path.Combine(gdb, l)), map, layerName: l);
                });
            }
            string png = r.ValueKind == JsonValueKind.Object && r.TryGetProperty("png", out var p) && p.ValueKind == JsonValueKind.String ? p.GetString() : null;
            return new ToolOutput(r.GetRawText(), png);
        }

        // ---- PDF digitizing (backend/pdf_digitize.py does the real work) ----

        // Passes the tool's own arguments straight through as the script's request, so the
        // argument names in ToolsJson are the script's field names.
        private static async Task<JsonElement> RunPdfScriptAsync(JsonElement args, string cmd, bool needsGdb = false)
        {
            var req = args.ValueKind == JsonValueKind.Object ? JsonNode.Parse(args.GetRawText()).AsObject() : new JsonObject();
            req["cmd"] = cmd;
            if (needsGdb)
                req["out_gdb"] = (Project.Current ?? throw new InvalidOperationException("No open ArcGIS Pro project.")).DefaultGeodatabasePath;
            return await PythonBackendService.RunJsonScriptAsync("pdf_digitize.py", req);
        }

        // Renders + calibrates the page (pixel -> ground units) and drops it in the map as a
        // georeferenced raster, at the bottom so digitized layers draw over it.
        private static async Task<ToolOutput> PdfAddToMapAsync(JsonElement a)
        {
            var map = ActiveMap();
            var r = await RunPdfScriptAsync(a, "calibrate");
            var png = r.GetProperty("png").GetString();
            var name = Path.GetFileNameWithoutExtension(png);
            await QueuedTask.Run(() =>
            {
                if (!map.GetLayersAsFlattenedList().Any(l => l.Name == name))
                    LayerFactory.Instance.CreateLayer<RasterLayer>(
                        new LayerCreationParams(new Uri(png)) { Name = name, MapMemberPosition = MapMemberPosition.AddToBottom }, map);
            });
            return r.GetRawText();
        }

        private static async Task<ToolOutput> PdfViewAsync(JsonElement a)
        {
            var r = await RunPdfScriptAsync(a, "preview", needsGdb: true); // out_gdb lets `overlay` read the project's classes
            return new ToolOutput(r.GetRawText(), r.GetProperty("preview_png").GetString());
        }

        private static async Task<ToolOutput> DigitizeAsync(JsonElement a, string cmd)
        {
            var map = ActiveMap();
            var r = await RunPdfScriptAsync(a, cmd, needsGdb: true);
            var fc = r.GetProperty("output_fc").GetString();
            var name = Str(a, "layer_name");
            await QueuedTask.Run(() =>
            {
                if (!map.GetLayersAsFlattenedList().Any(l => l.Name == name))
                    LayerFactory.Instance.CreateLayer(new Uri(fc), map, layerName: name);
            });
            return r.GetRawText();
        }

        private static async Task<string> DetectTreesAsync(JsonElement a)
        {
            var profile = Str(a, "profile") ?? "Oil Palm Plantation";
            if (!TreeCounterDockpaneViewModel.ProfileDefaults.TryGetValue(profile, out var d))
                throw new ArgumentException($"Unknown profile '{profile}'.");
            var (map, raster, exclude) = await ResolveAsync(a);

            var fcName = $"TreeCounter_{(profile == "Oil Palm Plantation" ? "palm" : "forest")}_{DateTime.Now:yyyyMMdd_HHmmss}";
            var outputFc = Path.Combine(Project.Current.DefaultGeodatabasePath, fcName);
            var r = await PythonBackendService.RunDetectionAsync(new DetectionRequest(
                raster, profile, outputFc, d.Sigma, d.ExgThreshold, d.MinSmooth,
                ExcludeClearedLand: Flag(a, "exclude_cleared", true), ExcludeFc: exclude));
            if (!r.Success) throw new InvalidOperationException(r.ErrorMessage);

            await AddResultAsync(map, r.OutputFc, fcName, () => SymbolFactory.Instance.ConstructPointSymbol(
                profile == "Oil Palm Plantation" ? ColorFactory.Instance.CreateRGBColor(230, 76, 60) : ColorFactory.Instance.CreateRGBColor(39, 174, 96),
                6, SimpleMarkerStyle.Circle));
            return JsonSerializer.Serialize(new
            {
                output_layer = fcName, tree_count = r.TreeCount, area_scanned_ha = r.AreaHa,
                filtered_on_cleared_ground = r.FilteredClearedCount, removed_inside_exclude_area = r.ExcludedByAreaCount,
            });
        }

        // Defaults mirror TreeCounterDockpaneViewModel.LandClearing.cs's field initialisers.
        private static async Task<string> DetectLandClearingAsync(JsonElement a)
        {
            var (map, raster, exclude) = await ResolveAsync(a);
            var fcName = $"LandClearing_{DateTime.Now:yyyyMMdd_HHmmss}";
            var outputFc = Path.Combine(Project.Current.DefaultGeodatabasePath, fcName);
            var r = await PythonBackendService.RunLandClearingAsync(new LandClearingRequest(
                raster, outputFc, ExgThreshold: 26, SmoothPx: 3, MinAreaM2: Num(a, "min_area_ha", 0.01) * 10000.0, ExcludeFc: exclude));
            if (!r.Success) throw new InvalidOperationException(r.ErrorMessage);

            await AddResultAsync(map, r.OutputFc, fcName, () => SymbolFactory.Instance.ConstructPolygonSymbol(
                ColorFactory.Instance.CreateRGBColor(200, 120, 60, 60), SimpleFillStyle.Solid,
                SymbolFactory.Instance.ConstructStroke(ColorFactory.Instance.CreateRGBColor(160, 90, 40), 1.5)));
            return JsonSerializer.Serialize(new { output_layer = fcName, polygon_count = r.PolygonCount, total_area_ha = r.AreaHa });
        }

        private static async Task<string> ExtractRoadsAsync(JsonElement a)
        {
            var (map, raster, _) = await ResolveAsync(a);
            var fcName = $"Roads_{DateTime.Now:yyyyMMdd_HHmmss}";
            var outputFc = Path.Combine(Project.Current.DefaultGeodatabasePath, fcName);
            var r = await PythonBackendService.RunRoadExtractionAsync(new RoadExtractionRequest(
                raster, outputFc, TreeCounterDockpaneViewModel.ROAD_EXG_THRESHOLD, TreeCounterDockpaneViewModel.DEFAULT_SMOOTH_PX,
                Num(a, "min_dangle_m", 5.0), Num(a, "max_width_m", 0)));
            if (!r.Success) throw new InvalidOperationException(r.ErrorMessage);

            await AddResultAsync(map, r.OutputFc, fcName, () => SymbolFactory.Instance.ConstructLineSymbol(
                ColorFactory.Instance.CreateRGBColor(240, 200, 40), 2.0));
            return JsonSerializer.Serialize(new { output_layer = fcName, segment_count = r.LineCount, total_length_km = r.LengthKm });
        }
    }
}
