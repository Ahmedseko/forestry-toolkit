using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.ComponentModel;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Threading;
using System.Windows;

namespace TreeCounterAddin
{
    // What the MCP is doing right now (shown in the Asisten MCP panel) and how long each tool usually takes,
    // learned from earlier runs and kept in mcp-durations.json (median of the last 15 successful runs).
    internal static class McpActivity
    {
        public sealed class Run : INotifyPropertyChanged
        {
            public string Name { get; init; }          // tool name as sent by the client
            public string Display { get; init; }       // e.g. "run_geoprocessing -> analysis.Buffer"
            public string Detail { get; init; }
            public DateTime Start { get; } = DateTime.Now;
            public double? EstimateSec { get; init; }
            public bool Waiting { get; set; }

            private Action _cancel;
            public bool CanCancel => _cancel != null;
            public void SetCancel(Action a) { _cancel = a; Raise(nameof(CanCancel)); }
            public void Stop() { try { _cancel?.Invoke(); } catch { } }

            private string _text = ""; private double _value; private bool _indeterminate = true;
            public string Text { get => _text; private set { _text = value; Raise(nameof(Text)); } }
            public double Value { get => _value; private set { _value = value; Raise(nameof(Value)); } }
            public bool Indeterminate { get => _indeterminate; private set { _indeterminate = value; Raise(nameof(Indeterminate)); } }

            public void Tick()
            {
                var el = (DateTime.Now - Start).TotalSeconds;
                var spent = Fmt(el);
                if (Waiting) { Indeterminate = true; Text = McpText.T($"waiting for your approval... {spent}", $"menunggu persetujuan Anda... {spent}"); return; }
                if (EstimateSec is not double est) { Indeterminate = true; Text = McpText.T($"{spent} - no timing data for this tool yet", $"{spent} - belum ada data waktu untuk tool ini"); return; }
                Indeterminate = false; Value = Math.Min(el / Math.Max(est, 1) * 100, 95);
                Text = el <= est
                    ? McpText.T($"{spent} of ~{Fmt(est)} expected (~{Fmt(est - el)} left)", $"{spent} dari perkiraan ~{Fmt(est)} (sisa ~{Fmt(est - el)})")
                    : McpText.T($"{spent} - taking longer than the usual ~{Fmt(est)}", $"{spent} - lebih lama dari perkiraan (~{Fmt(est)})");
            }

            private static string Fmt(double s) => s < 60 ? $"{Math.Max(Math.Round(s), 0)} {McpText.T("s", "dtk")}" : $"{(int)(s / 60)} {McpText.T("min", "mnt")} {(int)(s % 60)} {McpText.T("s", "dtk")}";
            public event PropertyChangedEventHandler PropertyChanged;
            private void Raise(string n) => PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(n));
        }

        public static readonly ObservableCollection<Run> Running = new();
        public static readonly AsyncLocal<Run> Current = new();
        public static string LastTool; public static DateTime LastWhen; public static bool LastOk = true;

        private static readonly string File_ = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "LandTreeAnalyzer", "mcp-durations.json");
        private static Dictionary<string, List<double>> _hist;
        private static readonly object L = new();

        private static Dictionary<string, List<double>> Hist()
        {
            if (_hist != null) return _hist;
            try { _hist = JsonSerializer.Deserialize<Dictionary<string, List<double>>>(File.ReadAllText(File_)); } catch { }
            return _hist ??= new();
        }

        // history key: the tool, or for run_geoprocessing / ribbon_run the inner tool so each has its own timing
        public static Run Begin(string name, string display, string detail)
        {
            double? est = null;
            lock (L) { if (Hist().TryGetValue(display, out var h) && h.Count > 0) est = h.OrderBy(x => x).ElementAt(h.Count / 2); }
            var r = new Run { Name = name, Display = display, Detail = detail, EstimateSec = est };
            Application.Current?.Dispatcher.InvokeAsync(() => Running.Add(r));
            return r;
        }

        public static void End(Run r, bool ok)
        {
            LastTool = r.Display; LastWhen = DateTime.Now; LastOk = ok;
            if (ok)
                lock (L)
                {
                    var h = Hist(); if (!h.TryGetValue(r.Display, out var l)) h[r.Display] = l = new();
                    l.Add(Math.Round((DateTime.Now - r.Start).TotalSeconds, 1)); if (l.Count > 15) l.RemoveAt(0);
                    try { Directory.CreateDirectory(Path.GetDirectoryName(File_)); File.WriteAllText(File_, JsonSerializer.Serialize(h)); } catch { }
                }
            Application.Current?.Dispatcher.InvokeAsync(() => Running.Remove(r));
        }
    }
}
