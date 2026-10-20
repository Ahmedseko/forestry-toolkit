using ArcGIS.Desktop.Framework;
using ArcGIS.Desktop.Framework.Contracts;
using System;
using System.Collections.ObjectModel;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Windows.Threading;

namespace TreeCounterAddin
{
    internal class McpPanelViewModel : DockPane
    {
        public const string DockPaneId = "TreeCounterAddin_McpPanel";

        public ObservableCollection<McpApproval.Item> Pending => McpApproval.Pending;
        public ObservableCollection<McpActivity.Run> Running => McpActivity.Running;
        public ObservableCollection<string> Log { get; } = new();
        private string _status = "";
        public string Status { get => _status; set => SetProperty(ref _status, value); }

        private readonly DispatcherTimer _timer; private int _n;

        public McpPanelViewModel()
        {
            _timer = new DispatcherTimer { Interval = TimeSpan.FromSeconds(1) };
            _timer.Tick += (_, _) => { foreach (var r in Running.ToList()) r.Tick(); if (++_n % 2 == 0) Refresh(); };
            _timer.Start();
            Refresh();
        }

        // the audit log is the single source of truth; show its newest lines
        private void Refresh()
        {
            try
            {
                Status = McpServer.IsRunning ? "Server MCP aktif di 127.0.0.1:8765" : "Server MCP tidak aktif";
                if (!File.Exists(McpPolicy.AuditPath)) return;
                string[] lines;
                using (var fs = new FileStream(McpPolicy.AuditPath, FileMode.Open, FileAccess.Read, FileShare.ReadWrite))
                using (var sr = new StreamReader(fs))
                    lines = sr.ReadToEnd().Split('\n', StringSplitOptions.RemoveEmptyEntries).TakeLast(15).Reverse().ToArray();
                var shown = lines.Select(Format).ToList();
                if (shown.SequenceEqual(Log)) return;
                Log.Clear();
                foreach (var s in shown) Log.Add(s);
            }
            catch { /* the log is being written; next tick */ }
        }

        private static string Format(string json)
        {
            try
            {
                using var d = System.Text.Json.JsonDocument.Parse(json);
                var r = d.RootElement;
                string G(string k) => r.TryGetProperty(k, out var v) && v.ValueKind == System.Text.Json.JsonValueKind.String ? v.GetString() : "";
                var ok = r.TryGetProperty("allowed", out var a) && a.ValueKind == System.Text.Json.JsonValueKind.True;
                var t = G("t"); if (t.Length > 11) t = t[11..];
                return $"{t}  {(ok ? "OK    " : "TOLAK ")} {G("tool")}  {G("result")}";
            }
            catch { return json; }
        }

        public void OpenFolder() => Process.Start(new ProcessStartInfo("explorer.exe", $"/select,\"{McpPolicy.PolicyPath}\"") { UseShellExecute = true });

        internal static void Show() => FrameworkApplication.DockPaneManager.Find(DockPaneId)?.Activate();
    }

    internal class McpPanelShowButton : ArcGIS.Desktop.Framework.Contracts.Button
    {
        protected override void OnClick() => McpPanelViewModel.Show();
    }
}
