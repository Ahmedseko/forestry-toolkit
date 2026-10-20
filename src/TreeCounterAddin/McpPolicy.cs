using ArcGIS.Desktop.Core;
using ArcGIS.Desktop.Framework.Threading.Tasks;
using ArcGIS.Desktop.Mapping;
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Text.RegularExpressions;
using System.Threading.Tasks;

namespace TreeCounterAddin
{
    // Permission model for everything the MCP can do inside ArcGIS Pro.
    //   Geoprocessing: each of the ~2000 tools is classified from its own parameter metadata (gp-catalog.json):
    //     read      runs freely
    //     write     creates NEW datasets: every output must be a path inside the allowed folders that does not exist yet
    //     in-place  modifies an existing dataset: the target must already live inside the allowed folders
    //     review    creates data at a location its parameters do not state: denied until the user allows it
    //     dangerous deletes / disables / publishes / administers: never runs
    //   Tools not in the catalog are denied. Tools that execute code (Calculate Field, Raster Calculator ...) also pass a token guard.
    //   Ribbon commands: see RibbonDecision. SDK edit tools: see McpSdk.
    // The user can override everything in %LOCALAPPDATA%\LandTreeAnalyzer\mcp-policy.json; every decision goes to mcp-audit.log.
    internal sealed class McpPolicy
    {
        public static readonly string PolicyPath = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            "LandTreeAnalyzer", "mcp-policy.json");
        public static readonly string AuditPath = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            "LandTreeAnalyzer", "mcp-audit.log");

        // user overrides (win over the catalog): tool -> output arg indexes / target arg indexes
        public Dictionary<string, int[]> Read { get; set; } = new(StringComparer.OrdinalIgnoreCase);
        public Dictionary<string, int[]> Write { get; set; } = new(StringComparer.OrdinalIgnoreCase);
        public Dictionary<string, int[]> InPlace { get; set; } = new(StringComparer.OrdinalIgnoreCase);
        public List<string> Dangerous { get; set; } = new();
        public List<string> ExtraAllowedRoots { get; set; } = new();
        public bool AllowOverwrite { get; set; } = false;
        public bool AllowDestructiveEdits { get; set; } = false;   // delete features through edit_delete_features
        public int MaxEditedFeatures { get; set; } = 5000;
        // ribbon: commands from these Pro modules (DAML files) may run; ids/prefixes ("esri_x_*") in RibbonAllow always may; RibbonDeny never
        public List<string> RibbonAllowSources { get; set; } = new() { "ADMapping.daml", "ArcGISLayout.daml" };
        public List<string> RibbonAllow { get; set; } = new();
        public List<string> RibbonDeny { get; set; } = new();

        private static McpPolicy _cur;
        private static DateTime _loadedFrom;

        public static McpPolicy Current
        {
            get
            {
                try
                {
                    var t = File.Exists(PolicyPath) ? File.GetLastWriteTimeUtc(PolicyPath) : DateTime.MinValue;
                    if (_cur == null || t != _loadedFrom)
                    {
                        if (!File.Exists(PolicyPath))
                        {
                            Directory.CreateDirectory(Path.GetDirectoryName(PolicyPath));
                            File.WriteAllText(PolicyPath, JsonSerializer.Serialize(new McpPolicy(), new JsonSerializerOptions { WriteIndented = true }));
                            t = File.GetLastWriteTimeUtc(PolicyPath);
                        }
                        _cur = JsonSerializer.Deserialize<McpPolicy>(File.ReadAllText(PolicyPath), new JsonSerializerOptions { PropertyNameCaseInsensitive = true }) ?? new McpPolicy();
                        _cur.Read = new(_cur.Read, StringComparer.OrdinalIgnoreCase);
                        _cur.Write = new(_cur.Write, StringComparer.OrdinalIgnoreCase);
                        _cur.InPlace = new(_cur.InPlace, StringComparer.OrdinalIgnoreCase);
                        _loadedFrom = t;
                    }
                }
                catch { _cur ??= new McpPolicy(); }   // a broken policy file never loosens the rules: built-in defaults apply
                return _cur;
            }
        }

        public static string Canonical(string tool)
        {
            tool = (tool ?? "").Trim();
            var i = tool.LastIndexOf('_');
            if (i > 0 && !tool.Contains('.'))
                tool = tool[(i + 1)..] + "." + tool[..i];     // "Buffer_analysis" -> "analysis.Buffer"
            return tool;
        }

        public sealed record Decision(string Tier, bool Allowed, string Reason, List<string> Outputs, List<string> Targets);

        private static readonly Regex CodeTokens = new(@"(__|\bimport\b|\bexec\b|\beval\b|\bopen\s*\(|\bos\s*\.|\bsys\s*\.|subprocess|shutil|\bcompile\b|getattr|setattr|globals|locals|\barcpy\b|pathlib|ctypes|socket|urllib|requests|\bwhile\s+True\b|input\s*\()",
            RegexOptions.IgnoreCase | RegexOptions.Compiled);

        public async Task<Decision> DecideAsync(string tool, IReadOnlyList<string> args)
        {
            tool = Canonical(tool);
            if (Dangerous.Any(d => d.Equals(tool, StringComparison.OrdinalIgnoreCase)))
                return Deny("dangerous", $"'{tool}' is on your dangerous list.");
            string tier; List<int> outIdx = new(), tgtIdx = new(), joinIdx = new(); bool code = false; string reason = "";
            if (Read.ContainsKey(tool)) tier = "read";
            else if (Write.TryGetValue(tool, out var wi)) { tier = "write"; outIdx = wi.ToList(); }
            else if (InPlace.TryGetValue(tool, out var ii)) { tier = "in-place"; tgtIdx = ii.ToList(); }
            else
            {
                var cat = McpCatalog.Gp();
                if (cat == null)
                    return Deny("catalog", "the geoprocessing catalog is not ready yet (it is built in the background, a few minutes after the first start). Retry shortly.");
                if (!cat.Tools.TryGetValue(tool, out var e))
                    return Deny("unknown", $"'{tool}' is not an installed geoprocessing tool (check the name with gp_search).");
                tier = e.Tier == "inplace" ? "in-place" : e.Tier; outIdx = e.Outputs; tgtIdx = e.Targets; joinIdx = e.Join; code = e.Code; reason = e.Reason;
                if (tier == "dangerous") return Deny("dangerous", $"'{tool}' is classified dangerous: {reason}. Never runs from MCP.");
                if (tier == "review") return Deny("review", $"'{tool}' {reason}. Denied until you allow it: add it to Write/InPlace in {PolicyPath} with the right argument indexes.");
            }
            if (code)
            {
                var bad = args.Select(a => CodeTokens.Match(a ?? "")).FirstOrDefault(m => m.Success);
                if (bad != null)
                    return Deny("code", $"'{tool}' runs expressions as code and an argument contains '{bad.Value}', which is not allowed. Use plain field names and arithmetic.");
            }
            if (tier == "read") return new Decision("read", true, "read-only tool", new(), new());

            var roots = await AllowedRootsAsync();
            if (tier == "write")
            {
                var outs = new List<string>();
                if (outIdx.Count == 0 && joinIdx.Count != 2) return Deny("write", $"'{tool}' has no explicit output parameter in the catalog.");
                var values = new List<string>();
                if (joinIdx.Count == 2)
                {
                    int w = joinIdx[0], n = joinIdx[1];
                    if (w >= args.Count || n >= args.Count || string.IsNullOrWhiteSpace(args[w]) || string.IsNullOrWhiteSpace(args[n]))
                        return Deny("write", $"'{tool}' needs both the output location (#{w}) and the output name (#{n}).");
                    var nm = args[n].Trim();
                    if (tool.EndsWith("CreateFileGDB", StringComparison.OrdinalIgnoreCase) && !nm.EndsWith(".gdb", StringComparison.OrdinalIgnoreCase)) nm += ".gdb";
                    if (nm.Contains('\\') || nm.Contains('/') || nm.Contains("..")) return Deny("write", "the output name must be a plain name, not a path.");
                    values.Add(Path.Combine(args[w].Trim().Trim('"'), nm));
                }
                foreach (var i in outIdx)
                {
                    if (i >= args.Count || string.IsNullOrWhiteSpace(args[i]))
                        return Deny("write", $"output parameter #{i} of '{tool}' is missing - give an explicit output path inside the project");
                    values.Add(args[i]);
                }
                foreach (var val in values)
                {
                    var full = await ResolveOutputAsync(val);
                    if (!full.Ok) return Deny("write", full.Error);
                    if (!full.InMemory && !roots.Any(r => IsUnder(full.Path, r)))
                        return Deny("write", $"output '{full.Path}' is outside the allowed folders ({string.Join("; ", roots)}). Edit {PolicyPath} (ExtraAllowedRoots) to allow another.");
                    if (!full.InMemory && !AllowOverwrite && (Directory.Exists(full.Path) || File.Exists(full.Path) || await FeatureClassExistsAsync(full.Path)))
                        return Deny("write", $"output '{full.Path}' already exists; choose a new name (overwrite is off)");
                    outs.Add(full.Path);
                }
                return new Decision("write", true, "outputs are new and inside allowed folders", outs, new());
            }
            // in-place
            var tgts = new List<string>();
            foreach (var i in tgtIdx)
            {
                if (i >= args.Count || string.IsNullOrWhiteSpace(args[i]))
                    return Deny("in-place", $"target parameter #{i} of '{tool}' is missing");
                var path = await ResolveInputPathAsync(args[i]);
                if (path == null)
                    return Deny("in-place", $"cannot resolve '{args[i]}' to a dataset (use a full path or the name of a layer in the active map)");
                if (!roots.Any(r => IsUnder(path, r)))
                    return Deny("in-place", $"'{tool}' would modify '{path}', which is outside the allowed folders. In-place changes only run on the project's own data.");
                tgts.Add(path);
            }
            return new Decision("in-place", true, "target is inside allowed folders", new(), tgts);
        }

        private static Decision Deny(string tier, string reason) =>
            McpApproval.Granted.Value && McpApproval.Approvable(tier, reason) ? new(tier, true, "approved by the user in the panel", new(), new()) : new(tier, false, reason, new(), new());

        // ---------------- ribbon ----------------
        public Decision RibbonDecision(string id, McpCatalog.RibbonCmd c)
        {
            foreach (var d in RibbonDeny)
                if (Match(d, id)) return Deny("ribbon-denied", $"'{id}' is on your ribbon deny list.");
            if (c == null) return Deny("ribbon-unknown", $"'{id}' is not a known ribbon command (use ribbon_search).");
            if (RibbonDangerous.IsMatch(id) || RibbonDangerous.IsMatch(c.Caption ?? ""))
                return Deny("ribbon-dangerous", $"'{c.Caption ?? id}' looks like a delete / close / discard / publish command. Not run from MCP.");
            foreach (var a in RibbonAllow)
                if (Match(a, id)) return new Decision("ribbon-allowed", true, "on your ribbon allow list", new(), new());
            if (RibbonAllowSources.Any(s => string.Equals(s, c.Source?.Split('\\').LastOrDefault(), StringComparison.OrdinalIgnoreCase)))
                return new Decision("ribbon-view", true, "map / layout command (changes the project's view or layout, not source data)", new(), new());
            return Deny("ribbon-review", $"'{id}' ({c.Source}) can change data or project state. Denied until you add it to RibbonAllow in {PolicyPath} (an id or a prefix ending with *).");
        }

        private static readonly Regex RibbonDangerous = new(@"delete|remove|exit|close|signout|sign_out|uninstall|purge|clear|reset|discard|revert|erase|overwrite|publish|share|upload|truncate|drop|replace|rename|compact|disable|enable",
            RegexOptions.IgnoreCase | RegexOptions.Compiled);

        private static bool Match(string pattern, string id) =>
            pattern.EndsWith("*") ? id.StartsWith(pattern[..^1], StringComparison.OrdinalIgnoreCase) : id.Equals(pattern, StringComparison.OrdinalIgnoreCase);

        // ---------------- helpers ----------------
        public async Task<List<string>> AllowedRootsAsync()
        {
            var roots = new List<string>();
            var p = Project.Current;
            if (p != null)
            {
                if (!string.IsNullOrEmpty(p.DefaultGeodatabasePath)) roots.Add(Full(p.DefaultGeodatabasePath));
                if (!string.IsNullOrEmpty(p.HomeFolderPath)) roots.Add(Full(p.HomeFolderPath));
            }
            roots.Add(Full(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "LandTreeAnalyzer")));
            roots.AddRange(ExtraAllowedRoots.Where(r => !string.IsNullOrWhiteSpace(r)).Select(Full));
            await Task.CompletedTask;
            return roots.Distinct(StringComparer.OrdinalIgnoreCase).ToList();
        }

        private static string Full(string path)
        {
            try { return Path.GetFullPath(path.Trim().Trim('"')); } catch { return path; }
        }

        public static bool IsUnder(string path, string root)
        {
            path = Full(path).TrimEnd('\\');
            root = Full(root).TrimEnd('\\');
            return path.Equals(root, StringComparison.OrdinalIgnoreCase) || path.StartsWith(root + "\\", StringComparison.OrdinalIgnoreCase);
        }

        public sealed record Resolved(bool Ok, string Path, bool InMemory, string Error);

        public async Task<Resolved> ResolveOutputAsync(string value)
        {
            var v = value.Trim().Trim('"');
            if (v.StartsWith("memory\\", StringComparison.OrdinalIgnoreCase) || v.StartsWith("in_memory\\", StringComparison.OrdinalIgnoreCase) ||
                v.StartsWith("memory/", StringComparison.OrdinalIgnoreCase))
                return new Resolved(true, v, true, null);
            if (v.Contains("..")) return new Resolved(false, null, false, "output path must not contain '..'");
            if (!v.Contains('\\') && !v.Contains('/') && !v.Contains(':'))
            {
                var gdb = Project.Current?.DefaultGeodatabasePath;
                if (string.IsNullOrEmpty(gdb)) return new Resolved(false, null, false, "no project open, cannot resolve a bare output name");
                return new Resolved(true, Path.Combine(gdb, v), false, null);
            }
            await Task.CompletedTask;
            return new Resolved(true, Full(v), false, null);
        }

        public static async Task<bool> FeatureClassExistsAsync(string path)
        {
            var gdbPos = path.IndexOf(".gdb\\", StringComparison.OrdinalIgnoreCase);
            if (gdbPos < 0) return false;
            var gdb = path[..(gdbPos + 4)];
            var name = path[(gdbPos + 5)..];
            if (!Directory.Exists(gdb) || name.Contains('\\')) return false;
            return await QueuedTask.Run(() =>
            {
                try
                {
                    using var g = new ArcGIS.Core.Data.Geodatabase(new ArcGIS.Core.Data.FileGeodatabaseConnectionPath(new Uri(gdb)));
                    var defs = g.GetDefinitions<ArcGIS.Core.Data.FeatureClassDefinition>().Select(d => d.GetName())
                        .Concat(g.GetDefinitions<ArcGIS.Core.Data.TableDefinition>().Select(d => d.GetName()));
                    return defs.Any(n => n.Equals(name, StringComparison.OrdinalIgnoreCase));
                }
                catch { return false; }
            });
        }

        public async Task<string> ResolveInputPathAsync(string value)
        {
            var v = value.Trim().Trim('"');
            if (v.Contains('\\') || v.Contains('/') || v.Contains(':'))
                return Full(v);
            if (MapView.Active == null) return null;
            return await QueuedTask.Run(() =>
            {
                var map = MapView.Active.Map;
                var l = map.GetLayersAsFlattenedList().FirstOrDefault(x => x.Name == v);
                if (l is FeatureLayer f) return f.GetPath()?.LocalPath;
                if (l is RasterLayer r) return r.GetPath()?.LocalPath;
                var tbl = map.GetStandaloneTablesAsFlattenedList().FirstOrDefault(x => x.Name == v);
                return tbl?.GetPath()?.LocalPath;
            });
        }

        // ---------------- audit ----------------
        private static readonly object AuditLock = new();
        public static void Audit(string tool, string tier, bool allowed, string detail, string result = null, long ms = 0)
        {
            try
            {
                lock (AuditLock)
                {
                    Directory.CreateDirectory(Path.GetDirectoryName(AuditPath));
                    var rec = JsonSerializer.Serialize(new { t = DateTime.Now.ToString("s"), tool, tier, allowed, detail = Trunc(detail, 600), result = Trunc(result, 400), ms });
                    File.AppendAllText(AuditPath, rec + Environment.NewLine);
                }
            }
            catch { /* logging must never break a call */ }
        }

        private static string Trunc(string s, int n) => s == null ? null : s.Length <= n ? s : s[..n] + "...";
    }
}
