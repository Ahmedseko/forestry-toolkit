using ArcGIS.Desktop.Framework;
using ArcGIS.Desktop.Framework.Contracts;
using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Windows;
using System.Windows.Threading;

namespace TreeCounterAddin
{
    internal class McpPanelViewModel : DockPane
    {
        public const string DockPaneId = "TreeCounterAddin_McpPanel";
        public const string Endpoint = "http://127.0.0.1:8765/mcp/";

        public ObservableCollection<McpApproval.Item> Pending => McpApproval.Pending;
        public ObservableCollection<McpActivity.Run> Running => McpActivity.Running;
        public ObservableCollection<string> Log { get; } = new();

        // ---- UI text, English by default; the indexer is bound as {Binding [key]} ----
        private static readonly Dictionary<string, (string En, string Id)> Tx = new()
        {
            ["title"] = ("MCP Assistant", "Asisten MCP"),
            ["now_using"] = ("Now using", "Sedang memakai"),
            ["last_tool"] = ("Last tool", "Tool terakhir"),
            ["none_yet"] = ("none yet", "belum ada"),
            ["running"] = ("Running now", "Sedang berjalan"),
            ["idle"] = ("Nothing is running", "Tidak ada proses berjalan"),
            ["stop"] = ("Stop", "Hentikan"),
            ["pending"] = ("Waiting for your approval", "Menunggu persetujuan Anda"),
            ["pending_note"] = ("Claude asked for something that is normally blocked. Only your click here can allow it, once. No answer in 3 minutes = rejected.", "Claude meminta aksi yang biasanya ditolak. Hanya klik Anda di sini yang bisa mengizinkannya, satu kali. Tanpa jawaban 3 menit = ditolak."),
            ["approve"] = ("Approve once", "Setuju sekali"),
            ["reject"] = ("Reject", "Tolak"),
            ["today"] = ("Today", "Hari ini"),
            ["calls"] = ("calls", "panggilan"),
            ["allowed"] = ("allowed", "diizinkan"),
            ["denied"] = ("denied", "ditolak"),
            ["failed"] = ("failed", "gagal"),
            ["avg"] = ("avg time", "rata-rata"),
            ["pause"] = ("Pause MCP", "Jeda MCP"),
            ["resume"] = ("Resume MCP", "Lanjutkan MCP"),
            ["paused_banner"] = ("MCP is PAUSED - every call is rejected until you resume.", "MCP DIJEDA - semua panggilan ditolak sampai Anda melanjutkan."),
            ["follow"] = ("Follow the work on the map", "Ikuti proses di peta"),
            ["history"] = ("Recent activity (15)", "Riwayat terbaru (15)"),
            ["rules"] = ("Safety rules", "Aturan keamanan"),
            ["rules_body"] = ("Writes and in-place changes only inside the folders below. Never overwrites. Deleting and anything risky asks you first.", "Tulis dan ubah hanya di dalam folder di bawah. Tidak pernah menimpa. Hapus dan hal berisiko selalu bertanya dulu."),
            ["open_policy"] = ("Open policy file", "Buka file aturan"),
            ["open_audit"] = ("Open audit log", "Buka log audit"),
            ["copy_endpoint"] = ("Copy server address", "Salin alamat server"),
            ["copied"] = ("Copied", "Tersalin"),
        };

        public string this[string key] => Tx.TryGetValue(key, out var t) ? McpText.T(t.En, t.Id) : key;

        public bool Follow { get => McpText.Follow; set { McpText.Follow = value; NotifyPropertyChanged(nameof(Follow)); } }
        public string LangLabel => McpText.Indonesian ? "EN | [ID]" : "[EN] | ID";
        public bool IsPaused => McpServer.Paused;
        public string PauseLabel => this[McpServer.Paused ? "resume" : "pause"];

        private string _status = "", _stats = "", _nowUsing = "", _rulesText = "", _toast = "";
        public string Status { get => _status; set => SetProperty(ref _status, value); }
        public string Stats { get => _stats; set => SetProperty(ref _stats, value); }
        public string NowUsing { get => _nowUsing; set => SetProperty(ref _nowUsing, value); }
        public string RulesText { get => _rulesText; set => SetProperty(ref _rulesText, value); }
        public string Toast { get => _toast; set => SetProperty(ref _toast, value); }

        private readonly DispatcherTimer _timer; private int _n;

        public McpPanelViewModel()
        {
            _timer = new DispatcherTimer { Interval = TimeSpan.FromSeconds(1) };
            _timer.Tick += (_, _) =>
            {
                foreach (var r in Running.ToList()) r.Tick();
                UpdateNowUsing();
                if (++_n % 2 == 0) Refresh();
                if (_n % 30 == 1) _ = LoadRulesAsync();
            };
            _timer.Start();
            Refresh();
            _ = LoadRulesAsync();
        }

        public void SwitchLanguage()
        {
            McpText.Indonesian = !McpText.Indonesian;
            NotifyPropertyChanged("Item[]"); NotifyPropertyChanged(nameof(PauseLabel)); NotifyPropertyChanged(nameof(LangLabel));
            _log = null; Refresh(); _ = LoadRulesAsync(); UpdateNowUsing();
        }

        public void TogglePause()
        {
            McpServer.Paused = !McpServer.Paused;
            McpPolicy.Audit("mcp", "control", true, McpServer.Paused ? "paused by the user" : "resumed by the user");
            NotifyPropertyChanged(nameof(IsPaused)); NotifyPropertyChanged(nameof(PauseLabel));
        }

        private void UpdateNowUsing()
        {
            var r = Running.FirstOrDefault();
            if (r != null) { NowUsing = this["now_using"] + ": " + string.Join(", ", Running.Select(x => x.Display).Distinct()); return; }
            NowUsing = McpActivity.LastTool == null ? this["last_tool"] + ": " + this["none_yet"]
                : $"{this["last_tool"]}: {McpActivity.LastTool}  ({(DateTime.Now - McpActivity.LastWhen).TotalSeconds:0}{McpText.T(" s ago", " dtk lalu")})";
        }

        private async System.Threading.Tasks.Task LoadRulesAsync()
        {
            try
            {
                var roots = await McpPolicy.Current.AllowedRootsAsync();
                RulesText = this["rules_body"] + "\n\n" + string.Join("\n", roots.Select(x => "  - " + x));
            }
            catch { RulesText = this["rules_body"]; }
        }

        // the audit log is the single source of truth; show its newest lines and today's totals
        private string[] _log;
        private void Refresh()
        {
            try
            {
                var up = DateTime.Now - McpServer.StartedAt;
                Status = McpServer.IsRunning
                    ? McpText.T($"MCP server active on 127.0.0.1:8765 - up {(int)up.TotalHours}h {up.Minutes:00}m", $"Server MCP aktif di 127.0.0.1:8765 - hidup {(int)up.TotalHours}j {up.Minutes:00}m")
                    : McpText.T("MCP server is not running", "Server MCP tidak aktif");
                NotifyPropertyChanged(nameof(IsPaused));
                if (!File.Exists(McpPolicy.AuditPath)) return;
                string[] lines;
                using (var fs = new FileStream(McpPolicy.AuditPath, FileMode.Open, FileAccess.Read, FileShare.ReadWrite))
                using (var sr = new StreamReader(fs))
                    lines = sr.ReadToEnd().Split('\n', StringSplitOptions.RemoveEmptyEntries);
                if (_log != null && _log.Length == lines.Length) return;
                _log = lines;
                var shown = lines.TakeLast(15).Reverse().Select(Format).ToList();
                Log.Clear(); foreach (var s in shown) Log.Add(s);
                ComputeStats(lines);
            }
            catch { /* the log is being written; next tick */ }
        }

        private void ComputeStats(string[] lines)
        {
            int calls = 0, ok = 0, denied = 0, failed = 0; double ms = 0; int msN = 0;
            var today = DateTime.Now.ToString("yyyy-MM-dd");
            foreach (var l in lines)
            {
                if (!l.Contains("\"t\":\"" + today)) continue;
                try
                {
                    using var d = JsonDocument.Parse(l); var r = d.RootElement;
                    var tier = r.GetProperty("tier").GetString();
                    if (tier is "approval" or "control") continue;
                    calls++;
                    var allowed = r.GetProperty("allowed").GetBoolean();
                    var res = r.TryGetProperty("result", out var rv) && rv.ValueKind == JsonValueKind.String ? rv.GetString() : "";
                    if (!allowed) denied++; else if (res.StartsWith("FAILED")) failed++; else ok++;
                    if (r.TryGetProperty("ms", out var m) && m.TryGetDouble(out var mm) && mm > 0) { ms += mm; msN++; }
                }
                catch { }
            }
            Stats = McpText.T($"{calls} calls  |  {ok} ok  |  {denied} denied  |  {failed} failed  |  avg {(msN > 0 ? (ms / msN / 1000).ToString("0.0") : "-")} s",
                              $"{calls} panggilan  |  {ok} ok  |  {denied} ditolak  |  {failed} gagal  |  rata-rata {(msN > 0 ? (ms / msN / 1000).ToString("0.0") : "-")} dtk");
        }

        private static string Format(string json)
        {
            try
            {
                using var d = JsonDocument.Parse(json);
                var r = d.RootElement;
                string G(string k) => r.TryGetProperty(k, out var v) && v.ValueKind == JsonValueKind.String ? v.GetString() : "";
                var ok = r.TryGetProperty("allowed", out var a) && a.ValueKind == JsonValueKind.True;
                var t = G("t"); if (t.Length > 11) t = t[11..];
                return $"{t}  {(ok ? "OK    " : McpText.T("DENIED", "TOLAK "))} {G("tool")}  {G("result")}";
            }
            catch { return json; }
        }

        public void OpenPolicy() => Process.Start(new ProcessStartInfo("explorer.exe", $"/select,\"{McpPolicy.PolicyPath}\"") { UseShellExecute = true });
        public void OpenAudit() => Process.Start(new ProcessStartInfo("explorer.exe", $"/select,\"{McpPolicy.AuditPath}\"") { UseShellExecute = true });

        public async void CopyEndpoint()
        {
            try { Clipboard.SetText(Endpoint); Toast = this["copied"]; await System.Threading.Tasks.Task.Delay(2000); Toast = ""; } catch { }
        }

        internal static void Show() => FrameworkApplication.DockPaneManager.Find(DockPaneId)?.Activate();
    }

    internal class McpPanelShowButton : ArcGIS.Desktop.Framework.Contracts.Button
    {
        protected override void OnClick() => McpPanelViewModel.Show();
    }
}
