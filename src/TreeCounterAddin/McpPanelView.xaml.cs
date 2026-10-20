using System.Windows;
using System.Windows.Controls;

namespace TreeCounterAddin
{
    public partial class McpPanelView : UserControl
    {
        public McpPanelView() => InitializeComponent();

        private static McpApproval.Item Of(object s) => (McpApproval.Item)((Button)s).Tag;
        private void Approve_Click(object s, RoutedEventArgs e) => McpApproval.Resolve(Of(s), true);
        private void Reject_Click(object s, RoutedEventArgs e) => McpApproval.Resolve(Of(s), false);
        private void Policy_Click(object s, RoutedEventArgs e) => (DataContext as McpPanelViewModel)?.OpenFolder();
    }
}
