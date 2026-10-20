using ArcGIS.Desktop.Framework;
using System;
using System.Collections.ObjectModel;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;

namespace TreeCounterAddin
{
    // One-shot approvals: when the policy would deny an action that a human could reasonably allow (review / dangerous
    // tools, ribbon commands that change data, deleting features), the MCP call waits here until YOU click Setuju or
    // Tolak in the "Asisten MCP" panel inside Pro. The click is the only way to approve - nothing sent over MCP can.
    internal static class McpApproval
    {
        public sealed class Item
        {
            public int Id { get; init; }
            public string Title { get; init; }
            public string Detail { get; init; }
            public string Reason { get; init; }
            internal TaskCompletionSource<bool> Tcs { get; init; }
        }

        public static readonly ObservableCollection<Item> Pending = new();
        private static int _next;
        public static readonly TimeSpan Timeout = TimeSpan.FromMinutes(3);

        // set while an approved call is being re-checked: Deny() in McpPolicy lets approvable tiers through once
        public static readonly AsyncLocal<bool> Granted = new();

        // approval cannot fix a malformed call or an existing output (overwrite stays off), so those never ask
        public static bool Approvable(string tier, string reason = null) =>
            tier is "dangerous" or "review" or "write" or "in-place" or "ribbon-review" or "ribbon-dangerous"
            && !(reason != null && (reason.Contains("already exists") || reason.Contains("must not contain") || reason.Contains("is missing")
                                    || reason.Contains("needs both") || reason.Contains("plain name") || reason.Contains("no explicit output")));

        public static async Task<bool> AskAsync(string title, string detail, string reason)
        {
            var item = new Item { Id = Interlocked.Increment(ref _next), Title = title, Detail = detail, Reason = reason, Tcs = new(TaskCreationOptions.RunContinuationsAsynchronously) };
            var disp = Application.Current.Dispatcher;
            var run = McpActivity.Current.Value;
            await disp.InvokeAsync(() =>
            {
                if (run != null) run.Waiting = true;
                Pending.Add(item);
                try { FrameworkApplication.DockPaneManager.Find(McpPanelViewModel.DockPaneId)?.Activate(); } catch { /* panel is optional */ }
            });
            McpPolicy.Audit(title, "approval", false, detail, "waiting for the user");
            var done = await Task.WhenAny(item.Tcs.Task, Task.Delay(Timeout));
            bool ok = done == item.Tcs.Task && item.Tcs.Task.Result;
            await disp.InvokeAsync(() => { Pending.Remove(item); if (run != null) run.Waiting = false; });
            McpPolicy.Audit(title, "approval", ok, detail, ok ? "approved by user" : done == item.Tcs.Task ? "rejected by user" : "no answer, timed out");
            return ok;
        }

        public static void Resolve(Item item, bool ok) => item.Tcs.TrySetResult(ok);
    }
}
