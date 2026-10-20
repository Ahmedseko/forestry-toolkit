using ArcGIS.Desktop.Framework;
using System;
using System.Collections.Generic;
using System.IO;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace TreeCounterAddin
{
    // Read access to the two catalogs the Python helpers generate from Pro's own metadata:
    //   gp-catalog.json      every geoprocessing tool, its parameters and its permission tier (backend/gp_catalog.py)
    //   ribbon-catalog.json  every ribbon tab / group / command from Pro's DAML files   (backend/ribbon_inventory.py)
    // Both are rebuilt in the background when missing or when ArcGIS Pro's version changed.
    internal static class McpCatalog
    {
        private static readonly string Dir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "LandTreeAnalyzer");
        public static readonly string GpPath = Path.Combine(Dir, "gp-catalog.json");
        public static readonly string RibbonPath = Path.Combine(Dir, "ribbon-catalog.json");
        private static readonly JsonSerializerOptions Opts = new() { PropertyNameCaseInsensitive = true };

        public sealed class GpParam { public int I { get; set; } public string N { get; set; } public string Dir { get; set; } public string Type { get; set; } public List<string> Dt { get; set; } public List<int> Deps { get; set; } }
        public sealed class GpTool
        {
            public string Tier { get; set; }
            public string Reason { get; set; }
            public List<int> Outputs { get; set; } = new();
            public List<int> Targets { get; set; } = new();
            public List<int> Join { get; set; } = new();
            public string Usage { get; set; }
            public bool Code { get; set; }
            public List<GpParam> Params { get; set; } = new();
        }
        public sealed class GpCatalog { public string Pro_version { get; set; } public int Tool_count { get; set; } public Dictionary<string, GpTool> Tools { get; set; } = new(StringComparer.OrdinalIgnoreCase); }

        public sealed class RibbonCmd
        {
            public string Kind { get; set; } public string Caption { get; set; } public string Tooltip { get; set; } public string Source { get; set; }
            public string ClassName { get; set; } public string Condition { get; set; } public string Category { get; set; } public string Keytip { get; set; }
            public string Group { get; set; } public string Tab { get; set; }
        }
        public sealed class RibbonTab { public string Caption { get; set; } public string Source { get; set; } public List<string> Groups { get; set; } = new(); }
        public sealed class RibbonGroup { public string Caption { get; set; } public string Source { get; set; } public List<string> Controls { get; set; } = new(); }
        public sealed class RibbonCatalog
        {
            public string Pro_version { get; set; }
            public Dictionary<string, RibbonTab> Tabs { get; set; } = new();
            public Dictionary<string, RibbonGroup> Groups { get; set; } = new();
            public Dictionary<string, RibbonCmd> Commands { get; set; } = new();
        }

        private static GpCatalog _gp; private static DateTime _gpT;
        private static RibbonCatalog _rb; private static DateTime _rbT;
        private static readonly object L = new();
        private static DateTime _lastBuild = DateTime.MinValue;

        public static string ProVersion()
        {
            try { var v = typeof(FrameworkApplication).Assembly.GetName().Version; return (v.Major - 10) + "." + v.Minor; } catch { return null; }
        }

        public static GpCatalog Gp()
        {
            lock (L)
            {
                if (!File.Exists(GpPath)) { EnsureBuilt(); return null; }
                var t = File.GetLastWriteTimeUtc(GpPath);
                if (_gp == null || t != _gpT)
                {
                    try { _gp = JsonSerializer.Deserialize<GpCatalog>(File.ReadAllText(GpPath), Opts); _gpT = t; }
                    catch { return null; }
                }
                var v = ProVersion();
                if (v != null && _gp?.Pro_version != null && !v.StartsWith(_gp.Pro_version.Substring(0, Math.Min(_gp.Pro_version.Length, 3))))
                    EnsureBuilt(force: true);
                return _gp;
            }
        }

        public static RibbonCatalog Ribbon()
        {
            lock (L)
            {
                if (!File.Exists(RibbonPath)) { EnsureBuilt(); return null; }
                var t = File.GetLastWriteTimeUtc(RibbonPath);
                if (_rb == null || t != _rbT)
                {
                    try { _rb = JsonSerializer.Deserialize<RibbonCatalog>(File.ReadAllText(RibbonPath), Opts); _rbT = t; }
                    catch { return null; }
                }
                return _rb;
            }
        }

        // starts the generators in the background (the geoprocessing catalog takes a few minutes); at most once per 10 minutes
        public static void EnsureBuilt(bool force = false)
        {
            lock (L)
            {
                if (DateTime.UtcNow - _lastBuild < TimeSpan.FromMinutes(10)) return;
                _lastBuild = DateTime.UtcNow;
                try
                {
                    if (force || !File.Exists(GpPath))
                        PythonBackendService.StartJsonScriptDetached("gp_catalog.py", new JsonObject());
                    if (force || !File.Exists(RibbonPath))
                        PythonBackendService.StartJsonScriptDetached("ribbon_inventory.py", new JsonObject());
                }
                catch { /* reported by the callers as "catalog not ready" */ }
            }
        }

        public static bool Building => DateTime.UtcNow - _lastBuild < TimeSpan.FromMinutes(10) && (!File.Exists(GpPath) || !File.Exists(RibbonPath));
    }
}
