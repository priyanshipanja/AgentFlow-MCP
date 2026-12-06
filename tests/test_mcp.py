"""Tests for JSON-RPC 2.0 MCP Server, Client, schema validation, and stdio transport."""

import os
import tempfile
import unittest

from src.mcp.client import InProcessMCPClient, MCPError, StdioMCPClient
from src.mcp.server import EnterpriseOpsMCPServer
from src.storage.store import WorkflowStore


class TestMCPProtocol(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "test_mcp.db")
        self.store = WorkflowStore(db_path=self.db_path)
        self.server = EnterpriseOpsMCPServer(store=self.store)
        self.client = InProcessMCPClient(server=self.server)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_initialize_and_discover_tools(self) -> None:
        info = self.client.initialize()
        self.assertEqual(info["serverInfo"]["name"], "agentflow-enterprise-ops-mcp")
        tools = {t["name"]: t for t in self.client.list_tools()}
        self.assertIn("query_incidents", tools)
        self.assertIn("execute_remediation", tools)
        self.assertFalse(self.client.requires_approval("query_incidents"))
        self.assertTrue(self.client.requires_approval("execute_remediation"))
        self.assertTrue(self.client.requires_approval("update_incident_status"))

    def test_schema_validation_blocks_invalid_arguments(self) -> None:
        with self.assertRaises(MCPError):
            self.client.call_tool("search_runbooks", {})
        with self.assertRaises(MCPError):
            self.client.call_tool(
                "execute_remediation",
                {"incident_id": "INC-1042", "service": "checkout-api", "action": "drop_db"},
            )

    def test_resources_read(self) -> None:
        resources = self.client.list_resources()
        uris = {r["uri"] for r in resources}
        self.assertIn("ops://incidents/active", uris)
        active = self.client.read_resource("ops://incidents/active")
        self.assertGreaterEqual(len(active), 1)
        self.assertTrue(all(item["status"] != "RESOLVED" for item in active))

    def test_stdio_subprocess_mcp_handshake(self) -> None:
        with StdioMCPClient() as stdio_client:
            tools_res = stdio_client.rpc("tools/list")
            tool_names = [t["name"] for t in tools_res["tools"]]
            self.assertIn("run_diagnostics", tool_names)
            diag_res = stdio_client.rpc(
                "tools/call",
                {"name": "run_diagnostics", "arguments": {"service": "checkout-api"}},
            )
            self.assertEqual(diag_res["structuredContent"]["status"], "DEGRADED")


if __name__ == "__main__":
    unittest.main()
