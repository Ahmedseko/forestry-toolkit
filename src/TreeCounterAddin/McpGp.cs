using ArcGIS.Desktop.Core;
using ArcGIS.Desktop.Core.Geoprocessing;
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
                        JsonValueKind.Array => string.Join(";", e.EnumerateArray().Select(x => x.ToString())),
                        JsonValueKind.Null => "",
                        _ => e.ToString(),
                    });
            bool dry = args.TryGetProperty("dry_run", out var d) && d.ValueKind == JsonValueKind.True;
            bool addToMap = !(args.TryGetProperty("add_to_map", out var am) && am.ValueKind == JsonValueKind.False);

            var canon = McpPolicy.Canonical(tool);
            if (Project.Current == null) throw new InvalidOperationException("No open ArcGIS Pro project.");
            var dec = await McpPolicy.Current.DecideAsync(canon, list);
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
                var res = await Geoprocessing.ExecuteToolAsync(canon, Geoprocessing.MakeValueArray(list.Cast<object>().ToArray()), env, null, null, flags);
                var msgs = res.Messages.Select(m => m.Text).Where(x => !string.IsNullOrWhiteSpace(x)).ToList();
                if (res.IsFailed)
                {
                    McpPolicy.Audit(canon, dec.Tier, true, string.Join(" | ", list), "FAILED: " + string.Join(" / ", msgs.TakeLast(4)), sw.ElapsedMilliseconds);
                    throw new InvalidOperationException("Geoprocessing failed (" + res.ErrorCode + "): " + string.Join(" / ", msgs.TakeLast(6)));
                }
                McpPolicy.Audit(canon, dec.Tier, true, string.Join(" | ", list), "ok " + res.ReturnValue, sw.ElapsedMilliseconds);
                return JsonSerializer.Serialize(new { ok = true, tool = canon, tier = dec.Tier, outputs = dec.Outputs, modified = dec.Targets, return_value = res.ReturnValue, seconds = Math.Round(sw.Elapsed.TotalSeconds, 1), messages = msgs.TakeLast(8) });
            }
            finally { OneAtATime.Release(); }
        }

        public static string Policy(JsonElement args)
        {
            var p = McpPolicy.Current;
            string q = args.ValueKind == JsonValueKind.Object && args.TryGetProperty("search", out var s) && s.ValueKind == JsonValueKind.String ? s.GetString() : null;
            bool Match(string x) => q == null || x.Contains(q, StringComparison.OrdinalIgnoreCase);
            return JsonSerializer.Serialize(new
            {
                policy_file = McpPolicy.PolicyPath,
                audit_log = McpPolicy.AuditPath,
                allowed_folders = new[] { Project.Current?.DefaultGeodatabasePath, Project.Current?.HomeFolderPath, "%LOCALAPPDATA%\\LandTreeAnalyzer" }.Concat(p.ExtraAllowedRoots).Where(x => !string.IsNullOrEmpty(x)),
                overwrite_allowed = p.AllowOverwrite,
                read = p.Read.Keys.Where(Match).OrderBy(x => x),
                write_outputs_must_be_new_and_inside_allowed_folders = p.Write.Where(k => Match(k.Key)).OrderBy(k => k.Key).Select(k => k.Key + " (output arg " + string.Join(",", k.Value) + ")"),
                in_place_target_must_be_inside_allowed_folders = p.InPlace.Where(k => Match(k.Key)).OrderBy(k => k.Key).Select(k => k.Key + " (target arg " + string.Join(",", k.Value) + ")"),
                dangerous_never_run = p.Dangerous.Where(Match).OrderBy(x => x),
                note = "A tool not listed here is treated as dangerous. Edit the policy file to add one; changes apply on the next call."
            });
        }
    }
}
