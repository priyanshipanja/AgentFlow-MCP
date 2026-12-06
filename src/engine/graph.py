"""Stateful DAG / State-Graph Orchestrator with Human-in-the-Loop (HITL) checkpointing."""

import time
from typing import Any, Callable, Dict, Optional

from src.agents.roles import (
    AuditCloserAgent,
    DiagnosticAgent,
    RemediationAgent,
    TriageAgent,
)
from src.mcp.client import InProcessMCPClient
from src.storage.store import WorkflowStore

END = "__END__"

NodeHandler = Callable[[Dict[str, Any], InProcessMCPClient], Dict[str, Any]]
RouterFn = Callable[[Dict[str, Any]], str]


class StateGraph:
    """Directed state-graph execution framework with cycle guardrails and HITL interrupts."""

    def __init__(self, store: WorkflowStore, mcp_client: InProcessMCPClient) -> None:
        self.store = store
        self.mcp = mcp_client
        self.nodes: Dict[str, NodeHandler] = {}
        self.node_agents: Dict[str, str] = {}
        self.edges: Dict[str, str] = {}
        self.conditional_edges: Dict[str, RouterFn] = {}
        self.entry_point: Optional[str] = None

    def add_node(self, name: str, handler: NodeHandler, agent_name: str) -> None:
        self.nodes[name] = handler
        self.node_agents[name] = agent_name

    def set_entry_point(self, name: str) -> None:
        self.entry_point = name

    def add_edge(self, src: str, dst: str) -> None:
        self.edges[src] = dst

    def add_conditional_edges(self, src: str, router: RouterFn) -> None:
        self.conditional_edges[src] = router

    def _next_node(self, current: str, state: Dict[str, Any]) -> str:
        if current in self.conditional_edges:
            return self.conditional_edges[current](state)
        return self.edges.get(current, END)

    def start_workflow(
        self,
        title: str,
        goal: str,
        workflow_type: str = "incident_response",
        max_steps: int = 15,
    ) -> Dict[str, Any]:
        """Create a new workflow run and execute until completion or HITL pause."""
        if not self.entry_point:
            raise RuntimeError("StateGraph has no entry_point configured.")

        wf = self.store.create_workflow(
            title=title,
            goal=goal,
            workflow_type=workflow_type,
            max_steps=max_steps,
            initial_state={"goal": goal, "workflow_type": workflow_type},
        )
        wf = self.store.update_workflow(
            wf["id"], status="RUNNING", current_node=self.entry_point
        )
        return self._run_loop(wf["id"])

    def resume_checkpoint(
        self,
        checkpoint_id: str,
        decision: str,
        reviewer_comment: str = "",
        modified_args: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Resolve a PENDING HITL checkpoint (APPROVED, MODIFIED, or REJECTED) and resume."""
        cp = self.store.get_checkpoint(checkpoint_id)
        if not cp:
            raise ValueError(f"Checkpoint '{checkpoint_id}' not found.")
        if cp["status"] != "PENDING":
            raise ValueError(f"Checkpoint '{checkpoint_id}' is already {cp['status']}.")

        norm_decision = decision.upper().strip()
        if norm_decision not in ("APPROVED", "MODIFIED", "REJECTED"):
            raise ValueError("Decision must be APPROVED, MODIFIED, or REJECTED.")

        wf_id = cp["workflow_id"]
        wf = self.store.get_workflow(wf_id)
        if not wf:
            raise ValueError(f"Workflow '{wf_id}' not found.")

        resolved_cp = self.store.resolve_checkpoint(
            checkpoint_id=checkpoint_id,
            decision=norm_decision,
            reviewer_comment=reviewer_comment,
            modified_args=modified_args if norm_decision == "MODIFIED" else None,
        )

        state = wf["state"]
        step_count = wf["step_count"]
        pending = state.pop("pending_tool_call", None) or {}

        self.store.append_trace(
            workflow_id=wf_id,
            step_index=step_count,
            agent_name="HumanReviewer",
            node_name=cp["node_name"],
            event_type=f"HITL_{norm_decision}",
            payload={
                "checkpoint_id": checkpoint_id,
                "tool_name": cp["tool_name"],
                "comment": reviewer_comment,
                "modified_args": modified_args,
            },
        )

        if norm_decision == "REJECTED":
            state["rejection_reason"] = reviewer_comment or "Rejected by human reviewer."
            self.store.update_workflow(
                wf_id,
                status="REJECTED",
                state=state,
                error_message=state["rejection_reason"],
            )
            return self.get_workflow_bundle(wf_id)

        # Execute the approved (or human-modified) MCP tool call
        final_args = resolved_cp["tool_args"]
        t0 = time.perf_counter()
        tool_result = self.mcp.call_tool(cp["tool_name"], final_args)
        dur = int((time.perf_counter() - t0) * 1000)

        result_key = pending.get("result_key", f"{cp['tool_name']}_result")
        state[result_key] = tool_result
        step_count += 1

        self.store.append_trace(
            workflow_id=wf_id,
            step_index=step_count,
            agent_name=cp["agent_name"],
            node_name=cp["node_name"],
            event_type="MCP_TOOL_EXECUTED",
            payload={
                "tool_name": cp["tool_name"],
                "tool_args": final_args,
                "result": tool_result,
            },
            duration_ms=dur,
        )

        next_node = self._next_node(cp["node_name"], state)
        self.store.update_workflow(
            wf_id,
            status="RUNNING",
            current_node=next_node,
            state=state,
            step_count=step_count,
        )
        return self._run_loop(wf_id)

    def _run_loop(self, workflow_id: str) -> Dict[str, Any]:
        """Advance the state graph until END, HITL pause, or max-step safeguard."""
        wf = self.store.get_workflow(workflow_id)
        if not wf:
            raise ValueError(f"Workflow '{workflow_id}' not found.")

        state = wf["state"]
        current_node = wf["current_node"]
        step_count = wf["step_count"]
        max_steps = wf["max_steps"]

        while current_node != END:
            if step_count >= max_steps:
                msg = f"Workflow aborted: exceeded max_steps budget ({max_steps})."
                self.store.append_trace(
                    workflow_id=workflow_id,
                    step_index=step_count,
                    agent_name="Orchestrator",
                    node_name=current_node,
                    event_type="MAX_STEPS_GUARDRAIL",
                    payload={"error": msg},
                )
                self.store.update_workflow(
                    workflow_id,
                    status="FAILED",
                    current_node=current_node,
                    state=state,
                    step_count=step_count,
                    error_message=msg,
                )
                return self.get_workflow_bundle(workflow_id)

            handler = self.nodes.get(current_node)
            if not handler:
                msg = f"Unknown state graph node: '{current_node}'."
                self.store.update_workflow(
                    workflow_id,
                    status="FAILED",
                    current_node=current_node,
                    state=state,
                    step_count=step_count,
                    error_message=msg,
                )
                return self.get_workflow_bundle(workflow_id)

            agent_name = self.node_agents[current_node]
            t0 = time.perf_counter()
            try:
                state = handler(state, self.mcp)
            except Exception as exc:
                dur = int((time.perf_counter() - t0) * 1000)
                self.store.append_trace(
                    workflow_id=workflow_id,
                    step_index=step_count + 1,
                    agent_name=agent_name,
                    node_name=current_node,
                    event_type="NODE_ERROR",
                    payload={"error": str(exc)},
                    duration_ms=dur,
                )
                self.store.update_workflow(
                    workflow_id,
                    status="FAILED",
                    current_node=current_node,
                    state=state,
                    step_count=step_count,
                    error_message=str(exc),
                )
                return self.get_workflow_bundle(workflow_id)

            dur = int((time.perf_counter() - t0) * 1000)
            step_count += 1

            self.store.append_trace(
                workflow_id=workflow_id,
                step_index=step_count,
                agent_name=agent_name,
                node_name=current_node,
                event_type="NODE_COMPLETED",
                payload={"node": current_node, "agent": agent_name},
                duration_ms=dur,
            )

            # Check if the agent proposed an MCP tool call requiring HITL approval
            pending = state.get("pending_tool_call")
            if pending:
                tool_name = pending["tool_name"]
                tool_args = pending["tool_args"]
                if self.mcp.requires_approval(tool_name):
                    risk_level = self.mcp.get_tool_risk(tool_name)
                    cp = self.store.create_checkpoint(
                        workflow_id=workflow_id,
                        node_name=current_node,
                        agent_name=pending.get("agent_name", agent_name),
                        tool_name=tool_name,
                        tool_args=tool_args,
                        risk_level=risk_level,
                        rationale=pending.get("rationale", "Requires human approval."),
                    )
                    self.store.append_trace(
                        workflow_id=workflow_id,
                        step_index=step_count,
                        agent_name="HITLGate",
                        node_name=current_node,
                        event_type="HITL_PAUSED",
                        payload={
                            "checkpoint_id": cp["id"],
                            "tool_name": tool_name,
                            "risk_level": risk_level,
                        },
                    )
                    self.store.update_workflow(
                        workflow_id,
                        status="AWAITING_APPROVAL",
                        current_node=current_node,
                        state=state,
                        step_count=step_count,
                    )
                    return self.get_workflow_bundle(workflow_id)

                # Non-gated low/medium risk tool: execute automatically
                tool_res = self.mcp.call_tool(tool_name, tool_args)
                result_key = pending.get("result_key", f"{tool_name}_result")
                state[result_key] = tool_res
                state.pop("pending_tool_call", None)

            current_node = self._next_node(current_node, state)
            self.store.update_workflow(
                workflow_id,
                status="RUNNING",
                current_node=current_node,
                state=state,
                step_count=step_count,
            )

        self.store.append_trace(
            workflow_id=workflow_id,
            step_index=step_count,
            agent_name="Orchestrator",
            node_name=END,
            event_type="WORKFLOW_COMPLETED",
            payload={"status": "COMPLETED"},
        )
        self.store.update_workflow(
            workflow_id,
            status="COMPLETED",
            current_node=END,
            state=state,
            step_count=step_count,
        )
        return self.get_workflow_bundle(workflow_id)

    def get_workflow_bundle(self, workflow_id: str) -> Dict[str, Any]:
        """Return workflow details along with its checkpoints and execution traces."""
        wf = self.store.get_workflow(workflow_id)
        if not wf:
            raise ValueError(f"Workflow '{workflow_id}' not found.")
        return {
            "workflow": wf,
            "checkpoints": self.store.list_checkpoints(workflow_id=workflow_id),
            "traces": self.store.get_traces(workflow_id=workflow_id),
        }


def build_incident_response_graph(
    store: WorkflowStore, mcp_client: Optional[InProcessMCPClient] = None
) -> StateGraph:
    """Assemble the default 4-agent Incident Response & Remediation State Graph."""
    client = mcp_client or InProcessMCPClient()
    client.initialize()

    triage = TriageAgent()
    diagnostic = DiagnosticAgent()
    remediation = RemediationAgent()
    closer = AuditCloserAgent()

    graph = StateGraph(store=store, mcp_client=client)
    graph.add_node("triage", triage.run, triage.name)
    graph.add_node("diagnose", diagnostic.run, diagnostic.name)
    graph.add_node("remediate", remediation.run, remediation.name)
    graph.add_node("close_incident", closer.run, closer.name)

    graph.set_entry_point("triage")
    graph.add_edge("triage", "diagnose")

    def route_after_diagnosis(state: Dict[str, Any]) -> str:
        metrics = state.get("diagnosis", {}).get("metrics", {})
        if metrics.get("status") == "HEALTHY":
            return END
        return "remediate"

    graph.add_conditional_edges("diagnose", route_after_diagnosis)
    graph.add_edge("remediate", "close_incident")
    graph.add_edge("close_incident", END)
    return graph
