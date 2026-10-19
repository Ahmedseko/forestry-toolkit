using ArcGIS.Desktop.Framework;
using ArcGIS.Desktop.Framework.Contracts;

namespace TreeCounterAddin
{
    internal class TreeCounterModule : Module
    {
        private static TreeCounterModule _this;

        public static TreeCounterModule Current =>
            _this ??= (TreeCounterModule)FrameworkApplication.FindModule("TreeCounterAddin_Module");

        // autoLoad="true" in Config.daml, so this runs at Pro startup - the MCP server is
        // available without opening the panel first.
        protected override bool Initialize()
        {
            McpServer.Start();
            return true;
        }

        protected override void Uninitialize() => McpServer.Stop();
    }
}
