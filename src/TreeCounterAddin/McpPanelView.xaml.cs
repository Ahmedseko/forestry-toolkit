using System.Windows;
using System.Windows.Controls;

namespace TreeCounterAddin
{
    public partial class McpPanelView : UserControl
    {
        public McpPanelView() => InitializeComponent();

        private McpPanelViewModel Vm => DataContext as McpPanelViewModel;
        private static McpApproval.Item Item(object s) => (McpApproval.Item)((Button)s).Tag;
        private void Approve_Click(object s, RoutedEventArgs e) => McpApproval.Resolve(Item(s), true);
        private void Reject_Click(object s, RoutedEventArgs e) => McpApproval.Resolve(Item(s), false);
        private void Stop_Click(object s, RoutedEventArgs e) => ((McpActivity.Run)((Button)s).Tag).Stop();
        private void Policy_Click(object s, RoutedEventArgs e) => Vm?.OpenPolicy();
        private void Audit_Click(object s, RoutedEventArgs e) => Vm?.OpenAudit();
        private void Copy_Click(object s, RoutedEventArgs e) => Vm?.CopyEndpoint();
        private void Lang_Click(object s, RoutedEventArgs e) => Vm?.SwitchLanguage();
        private void Pause_Click(object s, RoutedEventArgs e) => Vm?.TogglePause();
    }
}
