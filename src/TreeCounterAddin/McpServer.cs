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
          {"name":"extract_roads","description":"Extract road/trail centerlines from an orthophoto raster layer. Result is added to the map as a line layer.","inputSchema":{"type":"object","properties":{"raster_layer":{"type":"string","description":"Name of an RGB raster layer in the active map."},"min_dangle_m":{"type":"number","description":"Drop dangling stubs shorter than this, in metres (default 5)."},"max_width_m":{"type":"number","description":"0 = off (default). Per-site knob to cut quarry/stockpile pockets."}},"required":["raster_layer"]}}
        ]
        """;

        private static async Task<object> CallToolAsync(JsonElement p)
        {
            var name = p.GetProperty("name").GetString();
            var args = p.TryGetProperty("arguments", out var a) ? a : default;
            try
            {
                string text;
                if (name == "list_layers")
                {
                    text = await ListLayersAsync();
                }
                else
                {
                    if (!Busy.Wait(0))
                        throw new InvalidOperationException("Another analysis is already running - wait for it to finish.");
                    try
                    {
                        text = name switch
                        {
                            "detect_trees" => await DetectTreesAsync(args),
                            "detect_land_clearing" => await DetectLandClearingAsync(args),
                            "extract_roads" => await ExtractRoadsAsync(args),
                            _ => throw new ArgumentException($"Unknown tool: {name}"),
                        };
                    }
                    finally { Busy.Release(); }
                }
                return new { content = new[] { new { type = "text", text } }, isError = false };
            }
            catch (Exception ex)
            {
                return new { content = new[] { new { type = "text", text = ex.Message } }, isError = true };
            }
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

        private static async Task<string> ListLayersAsync()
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
