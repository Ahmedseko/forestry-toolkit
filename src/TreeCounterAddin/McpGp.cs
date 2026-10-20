using ArcGIS.Desktop.Core;
using ArcGIS.Desktop.Core.Geoprocessing;
using ArcGIS.Desktop.Framework.Threading.Tasks;
using ArcGIS.Desktop.Mapping;
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;

namespace TreeCounterAddin
{
    // run_geoprocessing / gp_policy: any ArcGIS Pro geoprocessing tool, gated by McpPolicy.
    internal static class McpGp
    {
        private static readonly SemaphoreSlim OneAtATime = new(1, 1);

        public static async Task<string> RunAsync(JsonElement args)
        {
            var tool = args.TryGetProperty("tool", out var t) && t.ValueKind == JsonValueKind.String ? t.GetString() : throw new ArgumentException("tool is required (e.g. analysis.Buffer)");
            var list = new List<string>();
            if (args.TryGetProperty("args", out var a) && a.ValueKind == JsonValueKind.Array)
                foreach (var e in a.EnumerateArray())
                    list.Add(e.ValueKind switch
                    {
                        JsonValueKind.String => e.GetString(),
                        JsonValueKind.Array => string.Join(";", e.EnumerateArray().Select(x => { var v = x.ToString(); return v.Contains(' ') && !v.StartsWith("'") ? "'" + v + "'" : v; })),   // multivalue paths with spaces must be quoted
                        JsonValueKind.Null => "",
                        _ => e.ToString(),
                    });
            bool dry = args.TryGetProperty("dry_run", out var d) && d.ValueKind == JsonValueKind.True;
            bool addToMap = !(args.TryGetProperty("add_to_map", out var am) && am.ValueKind == JsonValueKind.False);

            var canon = McpPolicy.Canonical(tool);
            if (Project.Current == null) throw new InvalidOperationException("No open ArcGIS Pro project.");
            var resolved = await ResolveLayerArgsAsync(canon, list);
            var dec = await McpPolicy.Current.DecideAsync(canon, list);
            if (!dec.Allowed && !dry && McpApproval.Approvable(dec.Tier, dec.Reason)
                && await McpApproval.AskAsync(McpText.T("Run ", "Jalankan ") + canon, string.Join(" | ", list), dec.Reason))
            {
                McpApproval.Granted.Value = true;
                try { dec = await McpPolicy.Current.DecideAsync(canon, list); } finally { McpApproval.Granted.Value = false; }
            }
            if (!dec.Allowed)
            {
                McpPolicy.Audit(canon, dec.Tier, false, string.Join(" | ", list), dec.Reason);
                throw new InvalidOperationException("DENIED (" + dec.Tier + "): " + dec.Reason);
            }
            if (dry)
            {
                McpPolicy.Audit(canon, dec.Tier, true, "dry-run " + string.Join(" | ", list));
                return JsonSerializer.Serialize(new { dry_run = true, tool = canon, tier = dec.Tier, would_write = dec.Outputs, would_modify = dec.Targets, args = list });
            }
            if (!await OneAtATime.WaitAsync(0))
                throw new InvalidOperationException("Another geoprocessing call is running - wait for it to finish.");
            var sw = Stopwatch.StartNew();
            try
            {
                var flags = GPExecuteToolFlags.RefreshProjectItems | (addToMap && dec.Outputs.Count > 0 ? GPExecuteToolFlags.AddOutputsToMap : GPExecuteToolFlags.None);
                var env = Geoprocessing.MakeEnvironmentArray(overwriteoutput: false);
                var cps = new CancellationTokenSource();
                McpActivity.Current.Value?.SetCancel(() => cps.Cancel());
                var res = await Geoprocessing.ExecuteToolAsync(canon, Geoprocessing.MakeValueArray(list.Cast<object>().ToArray()), env, cps.Token, null, flags);
                if (cps.IsCancellationRequested)
                {
                    McpPolicy.Audit(canon, dec.Tier, true, string.Join(" | ", list), "FAILED: stopped by the user", sw.ElapsedMilliseconds);
                    throw new InvalidOperationException("Stopped by the user in the Asisten MCP panel.");
                }
                var msgs = res.Messages.Select(m => m.Text).Where(x => !string.IsNullOrWhiteSpace(x)).ToList();
                if (res.IsFailed)
                {
                    McpPolicy.Audit(canon, dec.Tier, true, string.Join(" | ", list), "FAILED: " + string.Join(" / ", msgs.TakeLast(4)), sw.ElapsedMilliseconds);
                    throw new InvalidOperationException("Geoprocessing failed (" + res.ErrorCode + "): " + string.Join(" / ", msgs.TakeLast(6)));
                }
                McpPolicy.Audit(canon, dec.Tier, true, string.Join(" | ", list), "ok " + res.ReturnValue, sw.ElapsedMilliseconds);
                if (addToMap && dec.Outputs.Count > 0) await McpFollow.ZoomToAsync(System.IO.Path.GetFileName(dec.Outputs[0].TrimEnd(System.IO.Path.DirectorySeparatorChar)));
                return JsonSerializer.Serialize(new { ok = true, tool = canon, tier = dec.Tier, resolved_layers = resolved.Count == 0 ? null : resolved, outputs = dec.Outputs, modified = dec.Targets, return_value = res.ReturnValue, seconds = Math.Round(sw.Elapsed.TotalSeconds, 1), messages = msgs.TakeLast(8) });
            }
            finally { OneAtATime.Release(); }
        }

        // layer/raster inputs may be a part of the name or "@selected"; replaced by the exact layer name before the policy check
        private static async Task<Dictionary<string, string>> ResolveLayerArgsAsync(string canon, List<string> list)
        {
            var map = new Dictionary<string, string>();
            if (MapView.Active == null || !McpCatalog.Gp().Tools.TryGetValue(canon, out var t)) return map;
            string[] kinds = { "Feature Layer", "Raster Layer", "Table View", "Layer", "Mosaic Layer", "Feature Class", "Raster Dataset", "Table", "Dataset" };
            foreach (var p in t.Params)
            {
                if (p.Dir != "Input" || p.I >= list.Count || !p.Dt.Any(d => kinds.Contains(d))) continue;
                var v = list[p.I];
                if (string.IsNullOrWhiteSpace(v) || v.IndexOfAny(new[] { (char)92, '/', ';' }) >= 0 || v.StartsWith("'")) continue;
                var (layer, cands) = await QueuedTask.Run(() => McpLayers.Resolve(MapView.Active.Map, v));
                if (layer != null && layer.Name != v) { map[v] = layer.Name; list[p.I] = layer.Name; }
                else if (layer == null && cands.Count > 1)
                    throw new ArgumentException($"'{v}' matches several layers - use a longer part of the name or @selected: {string.Join(" | ", cands)}");
                else if (layer == null && v.StartsWith("@"))
                    throw new ArgumentException("no layer is selected in the Contents pane.");
            }
            return map;
        }

        public static string Policy(JsonElement args)
        {
            var p = McpPolicy.Current;
            var cat = McpCatalog.Gp();
            var tiers = cat?.Tools.Values.GroupBy(t => t.Tier).ToDictionary(g => g.Key, g => g.Count());
            return JsonSerializer.Serialize(new
            {
                policy_file = McpPolicy.PolicyPath,
                audit_log = McpPolicy.AuditPath,
                allowed_folders = new[] { Project.Current?.DefaultGeodatabasePath, Project.Current?.HomeFolderPath, "%LOCALAPPDATA%/LandTreeAnalyzer" }.Concat(p.ExtraAllowedRoots).Where(x => !string.IsNullOrEmpty(x)),
                overwrite_allowed = p.AllowOverwrite,
                destructive_edits_allowed = p.AllowDestructiveEdits,
                max_edited_features = p.MaxEditedFeatures,
                catalog = cat == null ? "not ready (being built in the background, a few minutes)" : (object)new { pro_version = cat.Pro_version, tools = cat.Tools.Count, by_tier = tiers },
                tiers = new
                {
                    read = "runs freely",
                    write = "creates NEW datasets inside the project (never overwrites)",
                    inplace = "modifies an existing dataset that already lives inside the project folders",
                    review = "creates data at an unstated location: denied until you allow it in the policy file",
                    dangerous = "delete / disable / publish / administer: never runs"
                },
                user_overrides = new { read = p.Read.Keys, write = p.Write.Keys, in_place = p.InPlace.Keys, dangerous = p.Dangerous },
                ribbon = new { allowed_sources = p.RibbonAllowSources, allow = p.RibbonAllow, deny = p.RibbonDeny },
                note = "Edit the policy file to change any of this; changes apply on the next call."
            });
        }

        public static string Search(JsonElement args)
        {
            var cat = McpCatalog.Gp();
            if (cat == null) return JsonSerializer.Serialize(new { ready = false, note = "geoprocessing catalog is being built in the background (a few minutes); retry shortly" });
            string q = Str(args, "query"), box = Str(args, "toolbox"), tier = Str(args, "tier");
            int limit = args.ValueKind == JsonValueKind.Object && args.TryGetProperty("limit", out var l) && l.ValueKind == JsonValueKind.Number ? Math.Clamp(l.GetInt32(), 1, 100) : 25;
            var words = (q ?? "").Split(' ', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries);
            var hits = cat.Tools.Where(kv =>
                (box == null || kv.Key.StartsWith(box + ".", StringComparison.OrdinalIgnoreCase)) &&
                (tier == null || kv.Value.Tier.Equals(tier, StringComparison.OrdinalIgnoreCase)) &&
                words.All(w => kv.Key.Contains(w, StringComparison.OrdinalIgnoreCase) || (kv.Value.Usage ?? "").Contains(w, StringComparison.OrdinalIgnoreCase) ||
                               kv.Value.Params.Any(pp => (pp.N ?? "").Contains(w, StringComparison.OrdinalIgnoreCase))))
                .OrderBy(kv => kv.Key.Length).Take(limit)
                .Select(kv => new { tool = kv.Key, tier = kv.Value.Tier, usage = kv.Value.Usage }).ToList();
            return JsonSerializer.Serialize(new { matches = hits.Count, limit, results = hits });
        }

        public static string Info(JsonElement args)
        {
            var cat = McpCatalog.Gp();
            if (cat == null) return JsonSerializer.Serialize(new { ready = false, note = "catalog is being built; retry shortly" });
            var tool = McpPolicy.Canonical(Str(args, "tool") ?? throw new ArgumentException("tool is required"));
            if (!cat.Tools.TryGetValue(tool, out var e))
                return JsonSerializer.Serialize(new { found = false, tool, hint = "use gp_search to find the exact name" });
            return JsonSerializer.Serialize(new
            {
                tool, tier = e.Tier, reason = e.Reason, runs_from_mcp = e.Tier is "read" or "write" or "inplace",
                output_parameter_indexes = e.Outputs, target_parameter_indexes = e.Targets, executes_code = e.Code, usage = e.Usage,
                parameters = e.Params.Select(x => new { index = x.I, name = x.N, direction = x.Dir, required = x.Type, data_types = x.Dt })
            });
        }

        private static string Str(JsonElement a, string k) =>
            a.ValueKind == JsonValueKind.Object && a.TryGetProperty(k, out var v) && v.ValueKind == JsonValueKind.String ? v.GetString() : null;
    }
}
