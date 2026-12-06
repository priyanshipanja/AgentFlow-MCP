"""Tests for Multi-Agent StateGraph, HITL checkpoints, arg modification, rejection, and cycle guard."""

import os
import tempfile
import unittest

from src.engine.graph import StateGraph, build_incident_response_graph
from src.mcp.client import InProcessMCPClient
from src.mcp.server import EnterpriseOpsMCPServer
from src.storage.store import WorkflowStore


class TestWorkflowHITL(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "test_wf.db")
        self.store = WorkflowStore(db_path=self.db_path)
        self.server = EnterpriseOpsMCPServer(store=self.store)
        self.mcp = InProcessMCPClient(server=self.server)
        self.mcp.initialize()
        self.graph = build_incident_response_graph(store=self.store, mcp_client=self.mcp)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_multi_gate_modify_and_complete(self) -> None:
        bundle = self.graph.start_workflow(
            title="Checkout Timeout Investigation",
            goal="Investigate checkout-api 504 timeouts for INC-1042 and remediate",
        )
        wf = bundle["workflow"]
        self.assertEqual(wf["status"], "AWAITING_APPROVAL")
        self.assertEqual(wf["current_node"], "remediate")
        self.assertEqual(len(bundle["checkpoints"]), 1)

        cp1 = bundle["checkpoints"][0]
        self.assertEqual(cp1["tool_name"], "execute_remediation")
        self.assertEqual(cp1["risk_level"], "CRITICAL")

        # Human modifies action from 'rollback' to 'flush_pool' and approves Gate 1
        modified_args = dict(cp1["tool_args"])
        modified_args["action"] = "flush_pool"
        bundle2 = self.graph.resume_checkpoint(
            checkpoint_id=cp1["id"],
            decision="MODIFIED",
            reviewer_comment="Flush Redis connection pool before rolling back.",
            modified_args=modified_args,
        )
        wf2 = bundle2["workflow"]
        self.assertEqual(wf2["status"], "AWAITING_APPROVAL")
        self.assertEqual(wf2["current_node"], "close_incident")
        self.assertIn("flush_pool", wf2["state"]["remediation_result"]["summary"])

        # Gate 2: update_incident_status (HIGH risk)
        pending_cps = [c for c in bundle2["checkpoints"] if c["status"] == "PENDING"]
        self.assertEqual(len(pending_cps), 1)
        cp2 = pending_cps[0]
        self.assertEqual(cp2["tool_name"], "update_incident_status")

        bundle3 = self.graph.resume_checkpoint(
            checkpoint_id=cp2["id"],
            decision="APPROVED",
            reviewer_comment="Verified SLA recovered.",
        )
        self.assertEqual(bundle3["workflow"]["status"], "COMPLETED")
        inc = self.store.query_incidents(keyword="INC-1042")[0]
        self.assertEqual(inc["status"], "RESOLVED")

    def test_hitl_rejection_prevents_mutation(self) -> None:
        bundle = self.graph.start_workflow(
            title="Auth Gateway Check",
            goal="Investigate auth-gateway latency spike INC-1041",
        )
        cp = bundle["checkpoints"][0]
        rejected = self.graph.resume_checkpoint(
            checkpoint_id=cp["id"],
            decision="REJECTED",
            reviewer_comment="Wait for canary window to complete.",
        )
        self.assertEqual(rejected["workflow"]["status"], "REJECTED")
        self.assertEqual(len(self.store.list_remediations()), 0)

    def test_max_steps_prevents_infinite_loop(self) -> None:
        cyclic_graph = StateGraph(store=self.store, mcp_client=self.mcp)
        cyclic_graph.add_node("loop_a", lambda s, m: s, "LoopAgentA")
        cyclic_graph.add_node("loop_b", lambda s, m: s, "LoopAgentB")
        cyclic_graph.set_entry_point("loop_a")
        cyclic_graph.add_edge("loop_a", "loop_b")
        cyclic_graph.add_edge("loop_b", "loop_a")

        res = cyclic_graph.start_workflow(
            title="Cycle Test", goal="Test cycle breaker", max_steps=4
        )
        self.assertEqual(res["workflow"]["status"], "FAILED")
        self.assertIn("max_steps", res["workflow"]["error_message"])


if __name__ == "__main__":
    unittest.main()
