using ArcGIS.Desktop.Framework;
using System;
using System.Linq;
using System.Text.Json;
using System.Threading.Tasks;
using System.Windows.Input;

namespace TreeCounterAddin
{
    // ribbon_search / ribbon_info / ribbon_run / ribbon_tabs: the whole ArcGIS Pro ribbon, from Pro's own DAML catalog.
    // Running a command is gated by McpPolicy.RibbonDecision (map / layout commands by default; everything else needs
    // an explicit allow in the policy file; delete / close / discard / publish style commands never run).
    internal static class McpRibbon
    {
        private static string Str(JsonElement a, string k) =>
            a.ValueKind == JsonValueKind.Object && a.TryGetProperty(k, out var v) && v.ValueKind == JsonValueKind.String ? v.GetString() : null;

        private static McpCatalog.RibbonCatalog CatOrNull() => McpCatalog.Ribbon();

        public static string Tabs(JsonElement args)
        {
            var c = CatOrNull();
            if (c == null) return NotReady();
            string q = Str(args, "query");
            var rows = c.Tabs.Where(kv => q == null || kv.Key.Contains(q, StringComparison.OrdinalIgnoreCase) || (kv.Value.Caption ?? "").Contains(q, StringComparison.OrdinalIgnoreCase))
                .Select(kv => new
                {
                    id = kv.Key, caption = kv.Value.Caption, module = kv.Value.Source?.Split('\\').LastOrDefault(),
                    groups = kv.Value.Groups.Count(g => c.Groups.ContainsKey(g)),
                    commands = kv.Value.Groups.Sum(g => c.Groups.TryGetValue(g, out var gg) ? gg.Controls.Count : 0)
                }).OrderByDescending(x => x.commands).Take(80).ToList();
            return JsonSerializer.Serialize(new { total_tabs = c.Tabs.Count, total_groups = c.Groups.Count, total_commands = c.Commands.Count, shown = rows.Count, tabs = rows });
        }

        public static string Search(JsonElement args)
        {
            var c = CatOrNull();
            if (c == null) return NotReady();
            string q = Str(args, "query"), tab = Str(args, "tab"), kind = Str(args, "kind"), group = Str(args, "group");
            int limit = args.ValueKind == JsonValueKind.Object && args.TryGetProperty("limit", out var l) && l.ValueKind == JsonValueKind.Number ? Math.Clamp(l.GetInt32(), 1, 100) : 25;
            var words = (q ?? "").Split(' ', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries);
            var pol = McpPolicy.Current;
            var rows = c.Commands.Where(kv =>
                    (kind == null || kv.Value.Kind.Equals(kind, StringComparison.OrdinalIgnoreCase)) &&
                    (tab == null || (kv.Value.Tab ?? "").Contains(tab, StringComparison.OrdinalIgnoreCase)) &&
                    (group == null || (kv.Value.Group ?? "").Contains(group, StringComparison.OrdinalIgnoreCase)) &&
                    words.All(w => kv.Key.Contains(w, StringComparison.OrdinalIgnoreCase) || (kv.Value.Caption ?? "").Contains(w, StringComparison.OrdinalIgnoreCase) ||
                                   (kv.Value.Tooltip ?? "").Contains(w, StringComparison.OrdinalIgnoreCase)))
                .OrderBy(kv => (kv.Value.Caption ?? kv.Key).Length).Take(limit)
                .Select(kv => new
                {
                    id = kv.Key, kind = kv.Value.Kind, caption = kv.Value.Caption, tab = kv.Value.Tab, group = kv.Value.Group,
                    tooltip = kv.Value.Tooltip.Length > 140 ? kv.Value.Tooltip[..140] + "..." : kv.Value.Tooltip,
                    may_run = pol.RibbonDecision(kv.Key, kv.Value).Allowed
                }).ToList();
            return JsonSerializer.Serialize(new { matches = rows.Count, limit, results = rows });
        }

        public static async Task<string> InfoAsync(JsonElement args)
        {
            var c = CatOrNull();
            if (c == null) return NotReady();
            var id = Str(args, "id") ?? throw new ArgumentException("id is required");
            c.Commands.TryGetValue(id, out var cmd);
            var dec = McpPolicy.Current.RibbonDecision(id, cmd);
            object live = null;
            try
            {
                live = await System.Windows.Application.Current.Dispatcher.InvokeAsync(() =>
                {
                    var w = FrameworkApplication.GetPlugInWrapper(id);
                    return w == null ? null : (object)new { enabled = w.Enabled, @checked = w.Checked, caption = w.Caption, tooltip = w.Tooltip, disabled_reason = w.Enabled ? null : w.DisabledTooltip };
                });
            }
            catch { /* wrapper not available */ }
            return JsonSerializer.Serialize(new { id, known = cmd != null, command = cmd, tab_caption = cmd?.Tab != null && c.Tabs.TryGetValue(cmd.Tab, out var t) ? t.Caption : null,
                                                  group_caption = cmd?.Group != null && c.Groups.TryGetValue(cmd.Group, out var g) ? g.Caption : null,
                                                  may_run = dec.Allowed, tier = dec.Tier, reason = dec.Reason, live_state = live });
        }

        public static async Task<string> RunAsync(JsonElement args)
        {
            var c = CatOrNull();
            if (c == null) return NotReady();
            var id = Str(args, "id") ?? throw new ArgumentException("id is required");
            string mode = Str(args, "action") ?? "run";                 // run | activate_tab | set_tool
            if (mode == "activate_tab")
            {
                if (!c.Tabs.ContainsKey(id)) throw new ArgumentException($"'{id}' is not a ribbon tab id (see ribbon_tabs).");
                McpPolicy.Audit("ribbon_run", "ribbon-view", true, "activate_tab " + id);
                await System.Windows.Application.Current.Dispatcher.InvokeAsync(() => FrameworkApplication.ActivateTab(id));
                return JsonSerializer.Serialize(new { ok = true, activated_tab = id });
            }
            c.Commands.TryGetValue(id, out var cmd);
            var dec = McpPolicy.Current.RibbonDecision(id, cmd);
            bool dryRun = args.TryGetProperty("dry_run", out var dr) && dr.ValueKind == JsonValueKind.True;
            if (!dec.Allowed && !dryRun && McpApproval.Approvable(dec.Tier, dec.Reason)
                && await McpApproval.AskAsync(McpText.T("Run ribbon command: ", "Jalankan menu ribbon: ") + (cmd?.Caption ?? id), id + (cmd?.Tab != null ? "  (tab " + cmd.Tab + ")" : ""), dec.Reason))
            {
                McpApproval.Granted.Value = true;
                try { dec = McpPolicy.Current.RibbonDecision(id, cmd); } finally { McpApproval.Granted.Value = false; }
            }
            if (!dec.Allowed)
            {
                McpPolicy.Audit("ribbon_run", dec.Tier, false, id, dec.Reason);
                throw new InvalidOperationException("DENIED (" + dec.Tier + "): " + dec.Reason);
            }
            bool dry = args.TryGetProperty("dry_run", out var d) && d.ValueKind == JsonValueKind.True;
            if (dry)
            {
                McpPolicy.Audit("ribbon_run", dec.Tier, true, "dry-run " + id);
                return JsonSerializer.Serialize(new { dry_run = true, id, kind = cmd.Kind, caption = cmd.Caption, tier = dec.Tier });
            }
            if (cmd.Kind == "tool" || mode == "set_tool")
            {
                McpPolicy.Audit("ribbon_run", dec.Tier, true, "set_tool " + id);
                await FrameworkApplication.SetCurrentToolAsync(id);
                return JsonSerializer.Serialize(new { ok = true, active_tool = id, caption = cmd.Caption, note = "the tool is now active in the map; it acts when a point is clicked in the map view" });
            }
            string result = await System.Windows.Application.Current.Dispatcher.InvokeAsync(() =>
            {
                var w = FrameworkApplication.GetPlugInWrapper(id);
                if (w == null) return "no live command for this id (its module may not be loaded)";
                if (!w.Enabled) return "command is currently disabled: " + (w.DisabledTooltip ?? "(no reason given)");
                if (w is ICommand cm)
                {
                    if (!cm.CanExecute(null)) return "command cannot execute right now";
                    cm.Execute(null);
                    return null;
                }
                return "command object does not support execution";
            });
            McpPolicy.Audit("ribbon_run", dec.Tier, result == null, id, result ?? "executed");
            if (result != null) throw new InvalidOperationException(result);
            return JsonSerializer.Serialize(new { ok = true, executed = id, caption = cmd.Caption, tier = dec.Tier, note = "a command may open a pane or dialog in Pro; check the screen" });
        }

        private static string NotReady() =>
            JsonSerializer.Serialize(new { ready = false, note = "the ribbon catalog is being built in the background (about a minute); retry shortly" });
    }
}
