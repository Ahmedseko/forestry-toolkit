using ArcGIS.Desktop.Framework.Threading.Tasks;
using ArcGIS.Desktop.Mapping;
using System;
using System.Linq;
using System.Text.Json;
using System.Threading.Tasks;

namespace TreeCounterAddin
{
    // "Follow the work": while a call runs, the map zooms to the layer it is working on, and to the new output layer
    // afterwards, so you can watch what Claude is doing. Best effort - a failed zoom never affects the call.
    internal static class McpFollow
    {
        private static readonly string[] Tools = { "run_geoprocessing", "layer_info", "layer_style", "layer_labels", "layer_definition_query", "layer_select", "layer_features", "field_statistics", "edit_attributes", "edit_add_features", "edit_delete_features" };

        public static async Task OnStartAsync(string tool, JsonElement args)
        {
            if (!McpText.Follow || MapView.Active == null || Array.IndexOf(Tools, tool) < 0 || args.ValueKind != JsonValueKind.Object) return;
            try
            {
                if (tool == "run_geoprocessing")
                {
                    if (!args.TryGetProperty("args", out var a) || a.ValueKind != JsonValueKind.Array) return;
                    foreach (var e in a.EnumerateArray())
                        if (e.ValueKind == JsonValueKind.String && await ZoomToAsync(e.GetString())) return;
                }
                else if (args.TryGetProperty("layer", out var l) && l.ValueKind == JsonValueKind.String) await ZoomToAsync(l.GetString());
            }
            catch { /* cosmetic */ }
        }

        // name or source path of a layer in the active map; false when none matches
        public static async Task<bool> ZoomToAsync(string nameOrPath)
        {
            var mv = MapView.Active;
            if (!McpText.Follow || mv == null || string.IsNullOrWhiteSpace(nameOrPath)) return false;
            try
            {
                var s = nameOrPath.Trim();
                if (s.StartsWith("'") && s.IndexOf('\'', 1) is var q and > 0) s = s[1..q];     // "'path with spaces' #"
                else if (s.EndsWith(" #")) s = s[..^2];
                string Norm(string p) => (p ?? "").Trim().TrimEnd('\\', '/').Replace('/', '\\');
                var layer = await QueuedTask.Run(() => McpLayers.Resolve(mv.Map, s).Layer ?? mv.Map.GetLayersAsFlattenedList().FirstOrDefault(l =>
                    (l is FeatureLayer or RasterLayer) && (string.Equals(l.Name, s, StringComparison.OrdinalIgnoreCase) ||
                    string.Equals(Norm(l switch { RasterLayer r => r.GetPath()?.LocalPath, FeatureLayer f => f.GetPath()?.LocalPath, _ => null }), Norm(s), StringComparison.OrdinalIgnoreCase))));
                if (layer == null) return false;
                await mv.ZoomToAsync(layer, false, TimeSpan.FromSeconds(0.6));
                return true;
            }
            catch { return false; }
        }
    }
}
