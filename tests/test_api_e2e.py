"""End-to-end HTTP Control Plane and /mcp JSON-RPC endpoint tests."""

import json
import os
import tempfile
import threading
import unittest
import urllib.request

from src.api.server import create_server


class TestAPIEndToEnd(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "test_api.db")
        self.server = create_server(host="127.0.0.1", port=0, db_path=self.db_path)
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def _req(self, path: str, method: str = "GET", payload=None):
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            headers={"Content-Type": "application/json"},
            method=method,
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_full_http_workflow_lifecycle_and_mcp_endpoint(self) -> None:
        # 1. Verify /mcp HTTP JSON-RPC works
        status, rpc_res = self._req(
            "/mcp",
            method="POST",
            payload={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        )
        self.assertEqual(status, 200)
        self.assertGreaterEqual(len(rpc_res["result"]["tools"]), 6)

        # 2. Launch workflow via REST API
        status, wf_bundle = self._req(
            "/api/workflows",
            method="POST",
            payload={"goal": "Investigate checkout-api INC-1042 timeouts"},
        )
        self.assertEqual(status, 201)
        self.assertEqual(wf_bundle["workflow"]["status"], "AWAITING_APPROVAL")

        # 3. Approve both checkpoints sequentially
        cp1 = wf_bundle["checkpoints"][0]
        _, wf_bundle2 = self._req(
            f"/api/checkpoints/{cp1['id']}/decision",
            method="POST",
            payload={"decision": "APPROVED", "comment": "Approved via API"},
        )
        cp2 = [c for c in wf_bundle2["checkpoints"] if c["status"] == "PENDING"][0]
        _, wf_bundle3 = self._req(
            f"/api/checkpoints/{cp2['id']}/decision",
            method="POST",
            payload={"decision": "APPROVED", "comment": "Close ticket"},
        )
        self.assertEqual(wf_bundle3["workflow"]["status"], "COMPLETED")

        # 4. Verify overview metrics reflect completed run
        _, overview = self._req("/api/overview")
        self.assertEqual(overview["completed_workflows"], 1)
        self.assertEqual(overview["awaiting_approval"], 0)


if __name__ == "__main__":
    unittest.main()
