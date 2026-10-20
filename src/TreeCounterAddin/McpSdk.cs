using ArcGIS.Core.CIM;
using ArcGIS.Core.Data;
using ArcGIS.Core.Geometry;
using ArcGIS.Desktop.Core;
using ArcGIS.Desktop.Core.Geoprocessing;
using ArcGIS.Desktop.Editing;
using ArcGIS.Desktop.Framework;
using ArcGIS.Desktop.Framework.Threading.Tasks;
using ArcGIS.Desktop.Layouts;
using ArcGIS.Desktop.Mapping;
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Threading.Tasks;

namespace TreeCounterAddin
{
    // Map / layer / selection / symbology / label / bookmark / layout / project / edit tools built on the ArcGIS Pro SDK.
    // Tiers (audit log): read = changes nothing; view = changes what the map shows (visibility, symbology, zoom, selection, labels,
    // definition query, bookmarks); project = adds/removes layers, saves the project, exports layouts; edit = changes feature data
    // (only layers whose data lives inside the project's folders; dry run unless apply:true; deleting needs AllowDestructiveEdits).
    internal static class McpSdk
    {
        // ---------------- JSON helpers ----------------
        private static string S(JsonElement a, string k) => a.ValueKind == JsonValueKind.Object && a.TryGetProperty(k, out var v) && v.ValueKind == JsonValueKind.String ? v.GetString() : null;
        private static bool B(JsonElement a, string k, bool def = false) => a.ValueKind == JsonValueKind.Object && a.TryGetProperty(k, out var v) ? v.ValueKind == JsonValueKind.True || (v.ValueKind != JsonValueKind.False && def) : def;
        private static double? D(JsonElement a, string k) => a.ValueKind == JsonValueKind.Object && a.TryGetProperty(k, out var v) && v.ValueKind == JsonValueKind.Number ? v.GetDouble() : null;
        private static int I(JsonElement a, string k, int def) => a.ValueKind == JsonValueKind.Object && a.TryGetProperty(k, out var v) && v.ValueKind == JsonValueKind.Number ? v.GetInt32() : def;
        private static string J(object o) => JsonSerializer.Serialize(o);

        private static Map ActiveMap() => MapView.Active?.Map ?? throw new InvalidOperationException("No active map view - open a map in ArcGIS Pro first (map_open).");

        private static Layer FindLayer(Map map, string name)
        {
            if (string.IsNullOrEmpty(name)) throw new ArgumentException("layer is required");
            var (layer, cands) = McpLayers.Resolve(map, name);
            if (layer != null) return layer;
            if (cands.Count > 1) throw new ArgumentException($"'{name}' matches several layers - use a longer part of the name or @selected: {string.Join(" | ", cands)}");
            throw new ArgumentException(name.StartsWith("@") ? "no layer is selected in the Contents pane." : $"layer '{name}' not found in the active map (see list_layers).");
        }

        private static FeatureLayer FindFeatureLayer(Map map, string name) =>
            FindLayer(map, name) as FeatureLayer ?? throw new ArgumentException($"'{name}' is not a feature layer.");

        private static string Audit(string tool, string tier, JsonElement a, string result = null)
        {
            McpPolicy.Audit(tool, tier, true, a.ValueKind == JsonValueKind.Object ? a.GetRawText() : "", result);
            return result;
        }

        public static readonly string[] Names =
        {
            "project_info", "map_list", "map_open", "map_extent", "map_zoom", "layer_info", "layer_visibility", "layer_add", "layer_remove",
            "layer_definition_query", "layer_select", "selection_clear", "layer_style", "layer_labels", "layer_features", "field_statistics",
            "bookmark_list", "bookmark_add", "bookmark_apply", "bookmark_remove", "layout_list", "layout_export", "project_save",
            "edit_attributes", "edit_add_features", "edit_delete_features",
        };

        public static async Task<string> TryAsync(string name, JsonElement a)
        {
            switch (name)
            {
                case "project_info": return Audit(name, "read", a, await ProjectInfoAsync());
                case "map_list": return Audit(name, "read", a, await MapListAsync());
                case "map_open": return Audit(name, "view", a, await MapOpenAsync(S(a, "name")));
                case "map_extent": return Audit(name, "read", a, await MapExtentAsync());
                case "map_zoom": return Audit(name, "view", a, await MapZoomAsync(a));
                case "layer_info": return Audit(name, "read", a, await LayerInfoAsync(S(a, "layer")));
                case "layer_visibility": return Audit(name, "view", a, await LayerVisibilityAsync(S(a, "layer"), B(a, "visible", true)));
                case "layer_add": return Audit(name, "project", a, await LayerAddAsync(S(a, "path"), S(a, "name")));
                case "layer_remove": return Audit(name, "project", a, await LayerRemoveAsync(S(a, "layer")));
                case "layer_definition_query": return Audit(name, "view", a, await DefinitionQueryAsync(S(a, "layer"), S(a, "where")));
                case "layer_select": return Audit(name, "view", a, await SelectAsync(S(a, "layer"), S(a, "where"), S(a, "method") ?? "new"));
                case "selection_clear": return Audit(name, "view", a, await ClearSelectionAsync());
                case "layer_style": return Audit(name, "view", a, await StyleAsync(a));
                case "layer_labels": return Audit(name, "view", a, await LabelsAsync(S(a, "layer"), S(a, "field"), B(a, "enabled", true), D(a, "size")));
                case "layer_features": return Audit(name, "read", a, await FeaturesAsync(a));
                case "field_statistics": return Audit(name, "read", a, await FieldStatsAsync(S(a, "layer"), S(a, "field"), S(a, "where")));
                case "bookmark_list": return Audit(name, "read", a, await BookmarkListAsync());
                case "bookmark_add": return Audit(name, "view", a, await BookmarkAddAsync(S(a, "name")));
                case "bookmark_remove": return Audit(name, "project", a, await BookmarkRemoveAsync(S(a, "name")));
                case "bookmark_apply": return Audit(name, "view", a, await BookmarkApplyAsync(S(a, "name")));
                case "layout_list": return Audit(name, "read", a, await LayoutListAsync());
                case "layout_export": return Audit(name, "project", a, await LayoutExportAsync(a));
                case "project_save": return Audit(name, "project", a, await ProjectSaveAsync());
                case "edit_attributes": return Audit(name, "edit", a, await EditAttributesAsync(a));
                case "edit_add_features": return Audit(name, "edit", a, await EditAddAsync(a));
                case "edit_delete_features": return Audit(name, "edit", a, await EditDeleteAsync(a));
                default: return null;
            }
        }

        // ---------------- project / maps ----------------
        private static async Task<string> ProjectInfoAsync()
        {
            var p = Project.Current ?? throw new InvalidOperationException("No open ArcGIS Pro project.");
            return await QueuedTask.Run(() => J(new
            {
                name = p.Name, path = p.Path, home_folder = p.HomeFolderPath, default_geodatabase = p.DefaultGeodatabasePath, default_toolbox = p.DefaultToolboxPath,
                is_dirty = p.IsDirty,
                maps = p.GetItems<MapProjectItem>().Select(i => i.Name).ToList(),
                layouts = p.GetItems<LayoutProjectItem>().Select(i => i.Name).ToList(),
                active_map = MapView.Active?.Map.Name,
                active_map_crs = MapView.Active?.Map.SpatialReference == null ? null : (object)new { wkid = MapView.Active.Map.SpatialReference.Wkid, name = MapView.Active.Map.SpatialReference.Name },
            }));
        }

        private static async Task<string> MapListAsync() => await QueuedTask.Run(() => J(new
        {
            active = MapView.Active?.Map.Name,
            maps = Project.Current.GetItems<MapProjectItem>().Select(i => new { name = i.Name, type = i.MapType.ToString() }).ToList(),
        }));

        private static async Task<string> MapOpenAsync(string name)
        {
            var map = await QueuedTask.Run(() => Project.Current.GetItems<MapProjectItem>().FirstOrDefault(i => i.Name == name)?.GetMap())
                      ?? throw new ArgumentException($"map '{name}' not found (see map_list).");
            await FrameworkApplication.Panes.CreateMapPaneAsync(map);
            return J(new { ok = true, opened = name });
        }

        private static async Task<string> MapExtentAsync() => await QueuedTask.Run(() =>
        {
            var e = MapView.Active?.Extent ?? throw new InvalidOperationException("No active map view.");
            return J(new { xmin = e.XMin, ymin = e.YMin, xmax = e.XMax, ymax = e.YMax, wkid = e.SpatialReference?.Wkid, scale = MapView.Active.Camera.Scale });
        });

        private static async Task<string> MapZoomAsync(JsonElement a)
        {
            var mv = MapView.Active ?? throw new InvalidOperationException("No active map view.");
            string layer = S(a, "layer");
            if (layer != null)
            {
                var l = await QueuedTask.Run(() => FindLayer(mv.Map, layer));
                await mv.ZoomToAsync(l, B(a, "selected_only"));
                return J(new { ok = true, zoomed_to_layer = layer });
            }
            if (D(a, "x") is double x && D(a, "y") is double y)
            {
                await QueuedTask.Run(async () =>
                {
                    var sr = I(a, "wkid", 4326) is var w && w > 0 ? SpatialReferenceBuilder.CreateSpatialReference(w) : mv.Map.SpatialReference;
                    var pt = MapPointBuilderEx.CreateMapPoint(x, y, sr);
                    var pr = GeometryEngine.Instance.Project(pt, mv.Map.SpatialReference) as MapPoint ?? pt;
                    var cam = mv.Camera; cam.X = pr.X; cam.Y = pr.Y; if (D(a, "scale") is double sc) cam.Scale = sc;
                    await mv.ZoomToAsync(cam, TimeSpan.Zero);
                });
                return J(new { ok = true, centered_on = new { x, y } });
            }
            if (D(a, "xmin") is double x0 && D(a, "ymin") is double y0 && D(a, "xmax") is double x1 && D(a, "ymax") is double y1)
            {
                await QueuedTask.Run(async () =>
                {
                    var sr = I(a, "wkid", 0) is var w && w > 0 ? SpatialReferenceBuilder.CreateSpatialReference(w) : mv.Map.SpatialReference;
                    var env = EnvelopeBuilderEx.CreateEnvelope(x0, y0, x1, y1, sr);
                    await mv.ZoomToAsync(GeometryEngine.Instance.Project(env, mv.Map.SpatialReference), TimeSpan.Zero);
                });
                return J(new { ok = true, zoomed_to_extent = true });
            }
            throw new ArgumentException("give layer, or x+y (+wkid, scale), or xmin/ymin/xmax/ymax (+wkid)");
        }

        // ---------------- layers ----------------
        private static async Task<string> LayerInfoAsync(string layer) => await QueuedTask.Run(() =>
        {
            var l = FindLayer(ActiveMap(), layer);
            var o = new Dictionary<string, object> { ["name"] = l.Name, ["type"] = l.GetType().Name, ["visible"] = l.IsVisible };
            if (l is BasicFeatureLayer bf)
            {
                o["geometry_type"] = bf.ShapeType.ToString();
                o["crs_wkid"] = bf.GetSpatialReference()?.Wkid;
                o["path"] = bf.GetPath()?.LocalPath;
                var t = bf.GetTable();
                o["feature_count"] = t.GetCount();
                o["fields"] = t.GetDefinition().GetFields().Select(f => new { name = f.Name, alias = f.AliasName, type = f.FieldType.ToString(), length = f.Length }).ToList();
                var ex = bf.QueryExtent(); if (ex != null) o["extent"] = new { xmin = ex.XMin, ymin = ex.YMin, xmax = ex.XMax, ymax = ex.YMax };
                if (bf.GetDefinition() is CIMFeatureLayer cf) o["definition_query"] = cf.FeatureTable?.DefinitionExpression;
                if (l is FeatureLayer fl) o["selected_count"] = fl.GetSelection().GetCount();
            }
            else if (l is RasterLayer rl) { o["path"] = rl.GetPath()?.LocalPath; o["crs_wkid"] = rl.GetSpatialReference()?.Wkid; }
            return J(o);
        });

        private static async Task<string> LayerVisibilityAsync(string layer, bool visible)
        {
            await QueuedTask.Run(() => FindLayer(ActiveMap(), layer).SetVisibility(visible));
            return J(new { ok = true, layer, visible });
        }

        private static async Task<string> LayerAddAsync(string path, string name)
        {
            if (string.IsNullOrWhiteSpace(path)) throw new ArgumentException("path is required");
            var map = ActiveMap();
            await QueuedTask.Run(() =>
            {
                var uri = new Uri(path);
                var created = LayerFactory.Instance.CreateLayer(uri, map, layerName: name);
                if (created == null) throw new InvalidOperationException("Pro could not add that dataset: " + path);
            });
            return J(new { ok = true, added = path, name });
        }

        private static async Task<string> LayerRemoveAsync(string layer)
        {
            await QueuedTask.Run(() => { var m = ActiveMap(); m.RemoveLayer(FindLayer(m, layer)); });
            return J(new { ok = true, removed_from_map = layer, note = "only the map entry is removed; the data itself is not touched" });
        }

        private static async Task<string> DefinitionQueryAsync(string layer, string where) => await QueuedTask.Run(() =>
        {
            var fl = FindFeatureLayer(ActiveMap(), layer);
            var def = fl.GetDefinition() as CIMFeatureLayer ?? throw new InvalidOperationException("layer has no feature table definition");
            def.FeatureTable.DefinitionExpression = string.IsNullOrWhiteSpace(where) ? null : where;
            fl.SetDefinition(def);
            return J(new { ok = true, layer, definition_query = def.FeatureTable.DefinitionExpression, note = "an empty where clears the query" });
        });

        private static async Task<string> SelectAsync(string layer, string where, string method) => await QueuedTask.Run(() =>
        {
            var fl = FindFeatureLayer(ActiveMap(), layer);
            var m = method.ToLowerInvariant() switch { "add" => SelectionCombinationMethod.Add, "remove" => SelectionCombinationMethod.Subtract, "subset" => SelectionCombinationMethod.And, "xor" => SelectionCombinationMethod.XOR, _ => SelectionCombinationMethod.New };
            var sel = fl.Select(new QueryFilter { WhereClause = where ?? "" }, m);
            return J(new { ok = true, layer, selected_count = sel.GetCount() });
        });

        private static async Task<string> ClearSelectionAsync() => await QueuedTask.Run(() => { ActiveMap().ClearSelection(); return J(new { ok = true }); });

        // ---------------- symbology / labels ----------------
        private static CIMColor Color(string s, double alpha = 100)
        {
            s = (s ?? "#3366CC").Trim();
            if (s.StartsWith("#") && s.Length >= 7)
                return ColorFactory.Instance.CreateRGBColor(int.Parse(s.Substring(1, 2), NumberStyles.HexNumber), int.Parse(s.Substring(3, 2), NumberStyles.HexNumber), int.Parse(s.Substring(5, 2), NumberStyles.HexNumber), alpha);
            var p = s.Split(',', StringSplitOptions.TrimEntries).Select(double.Parse).ToArray();
            return ColorFactory.Instance.CreateRGBColor(p[0], p[1], p[2], p.Length > 3 ? p[3] : alpha);
        }

        private static async Task<string> StyleAsync(JsonElement a)
        {
            var layer = S(a, "layer");
            var lyrx = S(a, "lyrx_path");
            if (lyrx != null)
            {
                var res = await Geoprocessing.ExecuteToolAsync("management.ApplySymbologyFromLayer", Geoprocessing.MakeValueArray(layer, lyrx), null, null, null, GPExecuteToolFlags.None);
                if (res.IsFailed) throw new InvalidOperationException("ApplySymbologyFromLayer failed: " + string.Join(" / ", res.Messages.Select(m => m.Text).TakeLast(3)));
                return J(new { ok = true, layer, applied_lyrx = lyrx });
            }
            return await QueuedTask.Run(() =>
            {
                var fl = FindFeatureLayer(ActiveMap(), layer);
                var mode = S(a, "mode") ?? "simple";
                if (mode == "unique")
                {
                    var field = S(a, "field") ?? throw new ArgumentException("field is required for mode 'unique'");
                    var rd = new UniqueValueRendererDefinition(new List<string> { field });
                    fl.SetRenderer(fl.CreateRenderer(rd));
                    return J(new { ok = true, layer, mode, field });
                }
                var color = Color(S(a, "color"), D(a, "opacity") ?? 100);
                var outline = Color(S(a, "outline_color") ?? "#222222", 100);
                var size = D(a, "size") ?? 6; var width = D(a, "width") ?? 1.5;
                CIMSymbol sym = fl.ShapeType switch
                {
                    esriGeometryType.esriGeometryPoint or esriGeometryType.esriGeometryMultipoint => SymbolFactory.Instance.ConstructPointSymbol(color, size, SimpleMarkerStyle.Circle),
                    esriGeometryType.esriGeometryPolyline => SymbolFactory.Instance.ConstructLineSymbol(color, width),
                    esriGeometryType.esriGeometryPolygon => SymbolFactory.Instance.ConstructPolygonSymbol(color, S(a, "fill") == "none" ? SimpleFillStyle.Null : SimpleFillStyle.Solid, SymbolFactory.Instance.ConstructStroke(outline, width)),
                    _ => throw new InvalidOperationException("unsupported geometry type " + fl.ShapeType),
                };
                fl.SetRenderer(new CIMSimpleRenderer { Symbol = sym.MakeSymbolReference() });
                return J(new { ok = true, layer, mode = "simple" });
            });
        }

        private static async Task<string> LabelsAsync(string layer, string field, bool enabled, double? size) => await QueuedTask.Run(() =>
        {
            var fl = FindFeatureLayer(ActiveMap(), layer);
            var def = fl.GetDefinition() as CIMFeatureLayer ?? throw new InvalidOperationException("no feature layer definition");
            if (!enabled) { def.LabelVisibility = false; fl.SetDefinition(def); return J(new { ok = true, layer, labels = false }); }
            if (string.IsNullOrWhiteSpace(field)) throw new ArgumentException("field is required to turn labels on");
            var lc = def.LabelClasses?.FirstOrDefault();
            if (lc == null) { lc = new CIMLabelClass { Name = "MCP" }; def.LabelClasses = new[] { lc }; }
            lc.Expression = $"$feature[\"{field}\"]"; lc.ExpressionEngine = LabelExpressionEngine.Arcade; lc.Visibility = true;
            if (size.HasValue && lc.TextSymbol?.Symbol is CIMTextSymbol ts) ts.Height = size.Value;
            def.LabelVisibility = true;
            fl.SetDefinition(def);
            return J(new { ok = true, layer, labels = true, field });
        });

        // ---------------- attributes ----------------
        private static object Cell(object v) => v switch { null => null, DBNull => null, DateTime d => d.ToString("s"), Geometry => "(geometry)", byte[] => "(blob)", _ => v };

        private static async Task<string> FeaturesAsync(JsonElement a) => await QueuedTask.Run(() =>
        {
            var fl = FindFeatureLayer(ActiveMap(), S(a, "layer"));
            int limit = Math.Clamp(I(a, "limit", 20), 1, 500);
            var fields = new List<string>();
            if (a.TryGetProperty("fields", out var f) && f.ValueKind == JsonValueKind.Array) fields = f.EnumerateArray().Select(x => x.GetString()).ToList();
            var tbl = fl.GetTable();
            var defn = tbl.GetDefinition();
            var all = defn.GetFields().Where(x => x.FieldType != FieldType.Geometry && x.FieldType != FieldType.Blob && x.FieldType != FieldType.Raster).Select(x => x.Name).ToList();
            var use = fields.Count > 0 ? fields : all.Take(20).ToList();
            var qf = new QueryFilter { WhereClause = S(a, "where") ?? "", SubFields = string.Join(",", use.Concat(new[] { defn.GetObjectIDField() }).Distinct()) };
            var rows = new List<Dictionary<string, object>>();
            using var cur = fl.Search(qf);
            while (cur.MoveNext() && rows.Count < limit)
            {
                using var row = cur.Current;
                var r = new Dictionary<string, object>();
                foreach (var n in use.Prepend(defn.GetObjectIDField()).Distinct()) r[n] = Cell(row[n]);
                rows.Add(r);
            }
            return J(new { layer = fl.Name, returned = rows.Count, limit, total_in_layer = tbl.GetCount(), fields = use, rows });
        });

        private static async Task<string> FieldStatsAsync(string layer, string field, string where) => await QueuedTask.Run(() =>
        {
            var fl = FindFeatureLayer(ActiveMap(), layer);
            if (string.IsNullOrWhiteSpace(field)) throw new ArgumentException("field is required");
            long n = 0, nulls = 0; double sum = 0, min = double.MaxValue, max = double.MinValue; bool numeric = true;
            var uniq = new Dictionary<string, long>();
            using var cur = fl.Search(new QueryFilter { WhereClause = where ?? "", SubFields = field });
            while (cur.MoveNext())
            {
                using var row = cur.Current;
                var v = row[field];
                if (v == null || v is DBNull) { nulls++; continue; }
                n++;
                if (numeric && double.TryParse(Convert.ToString(v, CultureInfo.InvariantCulture), NumberStyles.Float, CultureInfo.InvariantCulture, out var d) && !(v is string))
                { sum += d; if (d < min) min = d; if (d > max) max = d; }
                else numeric = false;
                var k = Convert.ToString(v, CultureInfo.InvariantCulture) ?? "";
                if (uniq.Count < 5000 || uniq.ContainsKey(k)) uniq[k] = uniq.GetValueOrDefault(k) + 1;
            }
            return J(new
            {
                layer, field, count = n, nulls, unique_values = uniq.Count,
                numeric = numeric && n > 0 ? new { min, max, sum, mean = n > 0 ? sum / n : 0 } : null,
                top_values = uniq.OrderByDescending(kv => kv.Value).Take(15).Select(kv => new { value = kv.Key, count = kv.Value }),
            });
        });

        // ---------------- bookmarks ----------------
        private static async Task<string> BookmarkListAsync() => await QueuedTask.Run(() => J(new { bookmarks = ActiveMap().GetBookmarks().Select(b => b.Name).ToList() }));

        private static async Task<string> BookmarkAddAsync(string name)
        {
            if (string.IsNullOrWhiteSpace(name)) throw new ArgumentException("name is required");
            await QueuedTask.Run(() => { var mv = MapView.Active ?? throw new InvalidOperationException("No active map view."); mv.Map.AddBookmark(mv, name); });
            return J(new { ok = true, bookmark = name });
        }

        // a delete, so it needs the user's click in the Asisten MCP panel
        private static async Task<string> BookmarkRemoveAsync(string name)
        {
            var mv = MapView.Active ?? throw new InvalidOperationException("No active map view.");
            var bm = await QueuedTask.Run(() => mv.Map.GetBookmarks().FirstOrDefault(b => b.Name == name)) ?? throw new ArgumentException($"bookmark '{name}' not found.");
            if (!await McpApproval.AskAsync(McpText.T("Delete bookmark '" + name + "'", "Hapus bookmark '" + name + "'"), McpText.T("map: ", "peta: ") + mv.Map.Name, McpText.T("Deletes a bookmark.", "Menghapus bookmark.")))
                throw new InvalidOperationException("DENIED: removing a bookmark needs your approval in the Asisten MCP panel.");
            await QueuedTask.Run(() => mv.Map.RemoveBookmark(bm));
            return J(new { ok = true, removed = name });
        }

        private static async Task<string> BookmarkApplyAsync(string name)
        {
            var mv = MapView.Active ?? throw new InvalidOperationException("No active map view.");
            var bm = await QueuedTask.Run(() => mv.Map.GetBookmarks().FirstOrDefault(b => b.Name == name)) ?? throw new ArgumentException($"bookmark '{name}' not found.");
            await mv.ZoomToAsync(bm);
            return J(new { ok = true, applied = name });
        }

        // ---------------- layouts / project ----------------
        private static async Task<string> LayoutListAsync() => await QueuedTask.Run(() => J(new { layouts = Project.Current.GetItems<LayoutProjectItem>().Select(i => i.Name).ToList() }));

        private static async Task<string> LayoutExportAsync(JsonElement a)
        {
            var name = S(a, "layout"); var path = S(a, "path"); var fmt = (S(a, "format") ?? Path.GetExtension(path ?? "").TrimStart('.')).ToLowerInvariant();
            if (string.IsNullOrWhiteSpace(path)) throw new ArgumentException("path is required (e.g. D:\\project\\map.pdf)");
            var full = Path.GetFullPath(path);
            var roots = await McpPolicy.Current.AllowedRootsAsync();
            if (!roots.Any(r => McpPolicy.IsUnder(full, r))) throw new InvalidOperationException($"export path is outside the allowed folders ({string.Join("; ", roots)}).");
            if (File.Exists(full) && !McpPolicy.Current.AllowOverwrite) throw new InvalidOperationException("file already exists; choose a new name (overwrite is off).");
            int dpi = I(a, "dpi", 200);
            await QueuedTask.Run(() =>
            {
                var layout = Project.Current.GetItems<LayoutProjectItem>().FirstOrDefault(i => i.Name == name)?.GetLayout() ?? throw new ArgumentException($"layout '{name}' not found (see layout_list).");
                ExportFormat ef = fmt switch
                {
                    "pdf" => new PDFFormat { OutputFileName = full, Resolution = dpi },
                    "png" => new PNGFormat { OutputFileName = full, Resolution = dpi },
                    "jpg" or "jpeg" => new JPEGFormat { OutputFileName = full, Resolution = dpi },
                    _ => throw new ArgumentException("format must be pdf, png or jpg"),
                };
                layout.Export(ef);
            });
            return J(new { ok = true, exported = full, format = fmt, dpi });
        }

        private static async Task<string> ProjectSaveAsync()
        {
            var ok = await Project.Current.SaveAsync();
            return J(new { ok, saved = Project.Current.Path });
        }

        // ---------------- editing ----------------
        private static async Task<FeatureLayer> WritableLayerAsync(string name)
        {
            FeatureLayer fl = null; string path = null;
            await QueuedTask.Run(() => { fl = FindFeatureLayer(ActiveMap(), name); path = fl.GetPath()?.LocalPath; });
            var roots = await McpPolicy.Current.AllowedRootsAsync();
            if (path == null || !roots.Any(r => McpPolicy.IsUnder(path, r)))
                throw new InvalidOperationException($"layer '{name}' stores its data at '{path ?? "(unknown)"}', outside the allowed folders ({string.Join("; ", roots)}). Edits only run on the project's own data.");
            return fl;
        }

        private static object Val(JsonElement e) => e.ValueKind switch
        {
            JsonValueKind.String => e.GetString(),
            JsonValueKind.Number => e.TryGetInt64(out var l) ? l : e.GetDouble(),
            JsonValueKind.True => true, JsonValueKind.False => false, _ => null,
        };

        private static async Task<List<long>> OidsAsync(FeatureLayer fl, string where) => await QueuedTask.Run(() =>
        {
            var oidf = fl.GetTable().GetDefinition().GetObjectIDField();
            var l = new List<long>();
            using var cur = fl.Search(new QueryFilter { WhereClause = where ?? "", SubFields = oidf });
            while (cur.MoveNext()) { using var r = cur.Current; l.Add(Convert.ToInt64(r[oidf])); if (l.Count > McpPolicy.Current.MaxEditedFeatures + 1) break; }
            return l;
        });

        private static async Task<string> EditAttributesAsync(JsonElement a)
        {
            var fl = await WritableLayerAsync(S(a, "layer"));
            if (!a.TryGetProperty("set", out var set) || set.ValueKind != JsonValueKind.Object) throw new ArgumentException("set is required, e.g. {\"STATUS\":\"done\"}");
            var where = S(a, "where"); if (string.IsNullOrWhiteSpace(where)) throw new ArgumentException("where is required (use '1=1' to mean every feature)");
            var oids = await OidsAsync(fl, where);
            if (oids.Count > McpPolicy.Current.MaxEditedFeatures) throw new InvalidOperationException($"{oids.Count}+ features match; the limit is {McpPolicy.Current.MaxEditedFeatures} per call (MaxEditedFeatures).");
            var attrs = set.EnumerateObject().ToDictionary(p => p.Name, p => Val(p.Value));
            if (!B(a, "apply")) return J(new { dry_run = true, layer = fl.Name, would_edit = oids.Count, set = attrs, note = "pass apply:true to execute" });
            string err = null; bool ok = false;
            await QueuedTask.Run(async () =>
            {
                var op = new EditOperation { Name = "MCP: edit attributes" };
                foreach (var oid in oids) op.Modify(fl, oid, attrs);
                ok = await op.ExecuteAsync(); err = op.ErrorMessage;
            });
            if (!ok) throw new InvalidOperationException("edit failed: " + err);
            if (B(a, "save", true)) await Project.Current.SaveEditsAsync();
            return J(new { ok = true, edited = oids.Count, layer = fl.Name, set = attrs });
        }

        private static IEnumerable<Coordinate2D> Ring(JsonElement r) => r.EnumerateArray().Select(c => new Coordinate2D(c[0].GetDouble(), c[1].GetDouble()));

        private static Geometry BuildGeometry(JsonElement g, SpatialReference sr)
        {
            var type = g.GetProperty("type").GetString().ToLowerInvariant(); var c = g.GetProperty("coordinates");
            switch (type)
            {
                case "point": return MapPointBuilderEx.CreateMapPoint(c[0].GetDouble(), c[1].GetDouble(), sr);
                case "polyline": { var b = new PolylineBuilderEx(sr); if (c[0][0].ValueKind == JsonValueKind.Number) b.AddPart(Ring(c)); else foreach (var p in c.EnumerateArray()) b.AddPart(Ring(p)); return b.ToGeometry(); }
                case "polygon": { var b = new PolygonBuilderEx(sr); if (c[0][0].ValueKind == JsonValueKind.Number) b.AddPart(Ring(c)); else foreach (var p in c.EnumerateArray()) b.AddPart(Ring(p)); return b.ToGeometry(); }
                default: throw new ArgumentException("geometry.type must be point, polyline or polygon");
            }
        }

        private static async Task<string> EditAddAsync(JsonElement a)
        {
            var fl = await WritableLayerAsync(S(a, "layer"));
            if (!a.TryGetProperty("features", out var feats) || feats.ValueKind != JsonValueKind.Array || feats.GetArrayLength() == 0) throw new ArgumentException("features is required: [{geometry:{type,coordinates}, attributes:{...}}]");
            if (feats.GetArrayLength() > McpPolicy.Current.MaxEditedFeatures) throw new InvalidOperationException("too many features in one call");
            if (!B(a, "apply")) return J(new { dry_run = true, layer = fl.Name, would_add = feats.GetArrayLength(), note = "pass apply:true to execute" });
            string err = null; bool ok = false;
            await QueuedTask.Run(async () =>
            {
                var layerSr = fl.GetSpatialReference();
                var inSr = I(a, "wkid", 0) > 0 ? SpatialReferenceBuilder.CreateSpatialReference(I(a, "wkid", 0)) : layerSr;
                var op = new EditOperation { Name = "MCP: add features" };
                foreach (var f in feats.EnumerateArray())
                {
                    var geom = BuildGeometry(f.GetProperty("geometry"), inSr);
                    if (inSr.Wkid != layerSr.Wkid) geom = GeometryEngine.Instance.Project(geom, layerSr);
                    var at = new Dictionary<string, object> { ["SHAPE"] = geom };
                    if (f.TryGetProperty("attributes", out var ats) && ats.ValueKind == JsonValueKind.Object) foreach (var p in ats.EnumerateObject()) at[p.Name] = Val(p.Value);
                    op.Create(fl, at);
                }
                ok = await op.ExecuteAsync(); err = op.ErrorMessage;
            });
            if (!ok) throw new InvalidOperationException("add failed: " + err);
            if (B(a, "save", true)) await Project.Current.SaveEditsAsync();
            return J(new { ok = true, added = feats.GetArrayLength(), layer = fl.Name });
        }

        private static async Task<string> EditDeleteAsync(JsonElement a)
        {
            var fl = await WritableLayerAsync(S(a, "layer"));
            var where = S(a, "where"); if (string.IsNullOrWhiteSpace(where)) throw new ArgumentException("where is required");
            var oids = await OidsAsync(fl, where);
            if (oids.Count > McpPolicy.Current.MaxEditedFeatures) throw new InvalidOperationException("too many features match");
            if (B(a, "apply") && !McpPolicy.Current.AllowDestructiveEdits
                && !await McpApproval.AskAsync(McpText.T("Delete " + oids.Count + " feature(s) from " + fl.Name, "Hapus " + oids.Count + " fitur dari " + fl.Name), "where: " + where, McpText.T("Deleting features cannot be undone from MCP.", "Menghapus fitur tidak bisa dibatalkan dari MCP.")))
                throw new InvalidOperationException("DENIED: deleting features needs your approval in the Asisten MCP panel (or AllowDestructiveEdits in " + McpPolicy.PolicyPath + ").");
            if (!B(a, "apply")) return J(new { dry_run = true, layer = fl.Name, would_delete = oids.Count, note = "pass apply:true to execute" });
            string err = null; bool ok = false;
            await QueuedTask.Run(async () => { var op = new EditOperation { Name = "MCP: delete features" }; op.Delete(fl, oids); ok = await op.ExecuteAsync(); err = op.ErrorMessage; });
            if (!ok) throw new InvalidOperationException("delete failed: " + err);
            if (B(a, "save", true)) await Project.Current.SaveEditsAsync();
            return J(new { ok = true, deleted = oids.Count, layer = fl.Name });
        }
    }
}
