using ArcGIS.Desktop.Mapping;
using System;
using System.Collections.Generic;
using System.Linq;

namespace TreeCounterAddin
{
    // Friendly layer lookup so long names (e.g. "260714_LampunutView_1m.tif") need not be typed in full:
    //   "@selected"        the layer currently selected in the Contents pane
    //   exact name, then case-insensitive name, then a unique "contains" / all-words match ("lampunut", "lampunut 1m")
    // More than one match is never guessed - the candidates are returned so the caller can ask.
    internal static class McpLayers
    {
        public const string SelectedToken = "@selected";

        public static (Layer Layer, List<string> Candidates) Resolve(Map map, string q)
        {
            if (map == null || string.IsNullOrWhiteSpace(q)) return (null, new());
            q = q.Trim();
            var all = map.GetLayersAsFlattenedList().ToList();
            if (q.Equals(SelectedToken, StringComparison.OrdinalIgnoreCase) || q.Equals("@sel", StringComparison.OrdinalIgnoreCase))
            {
                var sel = MapView.Active?.GetSelectedLayers().FirstOrDefault();
                return (sel, new());
            }
            var exact = all.FirstOrDefault(l => l.Name == q);
            if (exact != null) return (exact, new());
            var ci = all.Where(l => string.Equals(l.Name, q, StringComparison.OrdinalIgnoreCase)).ToList();
            if (ci.Count == 1) return (ci[0], new());
            var words = q.Split(new[] { ' ', '_', '-', '.' }, StringSplitOptions.RemoveEmptyEntries);
            var hits = all.Where(l => l.Name.Contains(q, StringComparison.OrdinalIgnoreCase)).ToList();
            if (hits.Count == 0 && words.Length > 0)
                hits = all.Where(l => words.All(w => l.Name.Contains(w, StringComparison.OrdinalIgnoreCase))).ToList();
            if (hits.Count == 1) return (hits[0], new());
            if (hits.Count > 1)
            {
                var vis = hits.Where(l => l.IsVisible).ToList();      // several match: the only visible one is the likely target
                if (vis.Count == 1) return (vis[0], new());
                return (null, hits.Select(l => l.Name).Take(8).ToList());
            }
            return (null, new());
        }
    }
}
