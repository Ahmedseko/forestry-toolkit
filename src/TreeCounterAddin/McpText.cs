using System;
using System.IO;
using System.Text.Json;

namespace TreeCounterAddin
{
    // Language and display options of the Asisten MCP panel (English by default), kept in mcp-panel.json.
    internal static class McpText
    {
        private static readonly string F = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "LandTreeAnalyzer", "mcp-panel.json");
        private sealed class Opts { public bool Indonesian { get; set; } public bool Follow { get; set; } = true; }
        private static readonly Opts O = Load();

        public static bool Indonesian { get => O.Indonesian; set { O.Indonesian = value; Save(); } }
        public static bool Follow { get => O.Follow; set { O.Follow = value; Save(); } }
        public static string T(string en, string id) => O.Indonesian ? id : en;

        private static Opts Load() { try { return JsonSerializer.Deserialize<Opts>(File.ReadAllText(F)) ?? new(); } catch { return new(); } }
        private static void Save() { try { Directory.CreateDirectory(Path.GetDirectoryName(F)); File.WriteAllText(F, JsonSerializer.Serialize(O)); } catch { } }
    }
}
