using ArcGIS.Desktop.Core;
using ArcGIS.Desktop.Framework.Threading.Tasks;
using ArcGIS.Desktop.Mapping;
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Threading.Tasks;

namespace TreeCounterAddin
{
    // Permission model for MCP geoprocessing. Three tiers, decided per tool by name:
    //   read       - runs freely (no data is changed)
    //   write      - runs only if every OUTPUT lands inside an allowed root and does not already exist
    //   in-place   - changes an existing dataset (add field, calculate field, append ...): runs only if the TARGET
    //                already lives inside an allowed root (the project's own data), never on outside data
    //   dangerous  - never runs from the MCP (delete, truncate, overwrite source ...)
    // Anything not listed is treated as dangerous. The policy lives in %LOCALAPPDATA%\LandTreeAnalyzer\mcp-policy.json,
    // is created with these defaults on first use and can be edited; every decision is appended to mcp-audit.log.
    internal sealed class McpPolicy
    {
        public static readonly string PolicyPath = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            "LandTreeAnalyzer", "mcp-policy.json");
        public static readonly string AuditPath = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            "LandTreeAnalyzer", "mcp-audit.log");

        public Dictionary<string, int[]> Read { get; set; } = new(StringComparer.OrdinalIgnoreCase);       // tool -> (unused) input idx
        public Dictionary<string, int[]> Write { get; set; } = new(StringComparer.OrdinalIgnoreCase);      // tool -> output arg indexes
        public Dictionary<string, int[]> InPlace { get; set; } = new(StringComparer.OrdinalIgnoreCase);    // tool -> target arg indexes
        public List<string> Dangerous { get; set; } = new();
        public List<string> ExtraAllowedRoots { get; set; } = new();
        public bool AllowOverwrite { get; set; } = false;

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
                            File.WriteAllText(PolicyPath, JsonSerializer.Serialize(Defaults(), new JsonSerializerOptions { WriteIndented = true }));
                            t = File.GetLastWriteTimeUtc(PolicyPath);
                        }
                        _cur = JsonSerializer.Deserialize<McpPolicy>(File.ReadAllText(PolicyPath),
                            new JsonSerializerOptions { PropertyNameCaseInsensitive = true }) ?? Defaults();
                        _cur.Normalize();
                        _loadedFrom = t;
                    }
                }
                catch
                {
                    _cur ??= Defaults();   // a broken policy file must never loosen the rules: fall back to the built-in ones
                }
                return _cur;
            }
        }

        private void Normalize()
        {
            Read = new(Read, StringComparer.OrdinalIgnoreCase);
            Write = new(Write, StringComparer.OrdinalIgnoreCase);
            InPlace = new(InPlace, StringComparer.OrdinalIgnoreCase);
        }

        private static McpPolicy Defaults()
        {
            var p = new McpPolicy();
            foreach (var t in new[] { "management.GetCount", "management.GetRasterProperties", "management.GetCellValue" })
                p.Read[t] = Array.Empty<int>();
            // tool -> index of the output parameter (0-based, position in the tool's own parameter order)
            var w = new Dictionary<string, int>
            {
                ["analysis.Buffer"] = 1, ["analysis.Clip"] = 2, ["analysis.Erase"] = 2, ["analysis.Intersect"] = 1, ["analysis.Union"] = 1,
                ["analysis.Select"] = 1, ["analysis.SpatialJoin"] = 2, ["analysis.Identity"] = 2, ["analysis.Statistics"] = 1,
                ["analysis.PairwiseBuffer"] = 1, ["analysis.PairwiseClip"] = 2, ["analysis.PairwiseDissolve"] = 1,
                ["analysis.PairwiseIntersect"] = 1, ["analysis.PairwiseErase"] = 2, ["analysis.SplitByAttributes"] = 1,
                ["management.CopyFeatures"] = 1, ["management.CopyRows"] = 1, ["management.Dissolve"] = 1, ["management.Merge"] = 1,
                ["management.Project"] = 1, ["management.FeatureToPolygon"] = 1, ["management.FeatureToLine"] = 1,
                ["management.PolygonToLine"] = 1, ["management.FeatureVerticesToPoints"] = 1, ["management.FeatureToPoint"] = 1,
                ["management.MinimumBoundingGeometry"] = 1, ["management.CreateFeatureclass"] = 1, ["management.CreateTable"] = 1,
                ["management.Resample"] = 1, ["management.Clip"] = 1, ["management.CopyRaster"] = 1, ["management.MosaicToNewRaster"] = 1,
                ["management.CheckGeometry"] = 1, ["management.Rotate"] = 1, ["management.Mirror"] = 1,
                ["conversion.ExportFeatures"] = 1, ["conversion.ExportTable"] = 1, ["conversion.RasterToPolygon"] = 1,
                ["conversion.RasterToPolyline"] = 1, ["conversion.RasterToPoint"] = 1, ["conversion.PolygonToRaster"] = 2,
                ["conversion.FeatureToRaster"] = 2, ["conversion.TableToTable"] = 2,
            };
            foreach (var kv in w) p.Write[kv.Key] = new[] { kv.Value };
            // creating a file geodatabase / a feature dataset: output workspace is the parent folder or gdb
            p.Write["management.CreateFileGDB"] = new[] { 0 };
            var ip = new Dictionary<string, int>
            {
                ["management.AddField"] = 0, ["management.CalculateField"] = 0, ["management.AddGeometryAttributes"] = 0,
                ["management.AddSpatialIndex"] = 0, ["management.CalculateGeometryAttributes"] = 0,
                ["management.DefineProjection"] = 0, ["management.AddJoin"] = 0, ["management.RepairGeometry"] = 0,
                ["management.AddAttachments"] = 0,
            };
            foreach (var kv in ip) p.InPlace[kv.Key] = new[] { kv.Value };
            p.InPlace["management.Append"] = new[] { 1 };
            p.Dangerous = new List<string>
            {
                "management.Delete", "management.DeleteFeatures", "management.DeleteRows", "management.TruncateTable",
                "management.DeleteField", "management.DeleteIdentical", "management.DeleteRaster", "management.Compact",
                "management.Rename", "management.DeleteDomain", "management.RemoveJoin", "management.Integrate",
                "management.CalculateEndDate", "management.ArchiveTool",
                "management.ConvertDataToAnotherFormat", "management.UpdateOutput",
            };
            return p;
        }

        public static string Canonical(string tool)
        {
            tool = (tool ?? "").Trim();
            // "Buffer_analysis" (arcpy style) -> "analysis.Buffer"
            var i = tool.LastIndexOf('_');
            if (i > 0 && !tool.Contains('.'))
                tool = tool[(i + 1)..] + "." + tool[..i];
            return tool;
        }

        // ---- decisions ----
        public sealed record Decision(string Tier, bool Allowed, string Reason, List<string> Outputs, List<string> Targets);

        public async Task<Decision> DecideAsync(string tool, IReadOnlyList<string> args)
        {
            tool = Canonical(tool);
            if (Dangerous.Any(d => d.Equals(tool, StringComparison.OrdinalIgnoreCase)))
                return new Decision("dangerous", false, $"'{tool}' is on the dangerous list (deletes or overwrites data). Not allowed from MCP.", new(), new());
            if (Read.ContainsKey(tool))
                return new Decision("read", true, "read-only tool", new(), new());
            var roots = await AllowedRootsAsync();
            if (Write.TryGetValue(tool, out var outIdx))
            {
                var outs = new List<string>();
                foreach (var i in outIdx)
                {
                    if (i >= args.Count || string.IsNullOrWhiteSpace(args[i]))
                        return new Decision("write", false, $"output parameter #{i} of '{tool}' is missing - give an explicit output path inside the project", outs, new());
                    var full = await ResolveOutputAsync(args[i]);
                    if (!full.Ok)
                        return new Decision("write", false, full.Error, outs, new());
                    if (!full.InMemory && !roots.Any(r => IsUnder(full.Path, r)))
                        return new Decision("write", false, $"output '{full.Path}' is outside the allowed folders ({string.Join("; ", roots)}). Edit {PolicyPath} to allow more.", outs, new());
                    if (!full.InMemory && !AllowOverwrite && (Directory.Exists(full.Path) || File.Exists(full.Path) || await FeatureClassExistsAsync(full.Path)))
                        return new Decision("write", false, $"output '{full.Path}' already exists; choose a new name (overwrite is off)", outs, new());
                    outs.Add(full.Path);
                }
                return new Decision("write", true, "outputs inside allowed folders", outs, new());
            }
            if (InPlace.TryGetValue(tool, out var tgtIdx))
            {
                var tgts = new List<string>();
                foreach (var i in tgtIdx)
                {
                    if (i >= args.Count || string.IsNullOrWhiteSpace(args[i]))
                        return new Decision("in-place", false, $"target parameter #{i} of '{tool}' is missing", new(), tgts);
                    var path = await ResolveInputPathAsync(args[i]);
                    if (path == null)
                        return new Decision("in-place", false, $"cannot resolve '{args[i]}' to a dataset (use a full path or a layer name of the active map)", new(), tgts);
                    if (!roots.Any(r => IsUnder(path, r)))
                        return new Decision("in-place", false, $"'{tool}' would modify '{path}', which is outside the allowed folders. In-place changes are only allowed on the project's own data.", new(), tgts);
                    tgts.Add(path);
                }
                return new Decision("in-place", true, "target inside allowed folders", new(), tgts);
            }
            return new Decision("unknown", false, $"'{tool}' is not in the policy, so it is treated as dangerous. Add it to {PolicyPath} (Read / Write / InPlace) if it is safe.", new(), new());
        }

        // ---- helpers ----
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

        private sealed record Resolved(bool Ok, string Path, bool InMemory, string Error);

        private async Task<Resolved> ResolveOutputAsync(string value)
        {
            var v = value.Trim().Trim('"');
            if (v.StartsWith("memory\\", StringComparison.OrdinalIgnoreCase) || v.StartsWith("in_memory\\", StringComparison.OrdinalIgnoreCase) ||
                v.StartsWith("memory/", StringComparison.OrdinalIgnoreCase))
                return new Resolved(true, v, true, null);
            if (v.Contains("..")) return new Resolved(false, null, false, "output path must not contain '..'");
            if (!v.Contains('\\') && !v.Contains('/') && !v.Contains(':'))
            {
                // bare name: the geoprocessing workspace is the project's default geodatabase
                var gdb = Project.Current?.DefaultGeodatabasePath;
                if (string.IsNullOrEmpty(gdb)) return new Resolved(false, null, false, "no project open, cannot resolve a bare output name");
                return new Resolved(true, Path.Combine(gdb, v), false, null);
            }
            await Task.CompletedTask;
            return new Resolved(true, Full(v), false, null);
        }

        private static async Task<bool> FeatureClassExistsAsync(string path)
        {
            // gdb feature classes are not files: look for "<x>.gdb\<name>" via arcpy-free check of the layer table is overkill,
            // so ask the geoprocessing engine's own Exists through a cheap file probe of the gdb folder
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

        // a path, or the name of a layer in the active map -> the dataset path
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

        // ---- audit ----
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
