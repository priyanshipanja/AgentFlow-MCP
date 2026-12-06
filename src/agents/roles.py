"""Specialized autonomous agents that collaborate over shared workflow state via MCP tools."""

import json
import os
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

from src.mcp.client import InProcessMCPClient


class LLMReasoner:
    """Optional external LLM synthesis adapter with deterministic offline fallback."""

    @staticmethod
    def summarize_diagnosis(goal: str, incident: Dict[str, Any], metrics: Dict[str, Any]) -> str:
        api_key = os.environ.get("OPENAI_API_KEY", "").strip()
        if api_key:
            try:
                prompt = (
                    f"Goal: {goal}\nIncident: {json.dumps(incident)}\n"
                    f"Metrics: {json.dumps(metrics)}\n"
                    "Provide a concise 2-sentence root-cause diagnosis and remediation rationale."
                )
                req = urllib.request.Request(
                    "https://api.openai.com/v1/chat/completions",
                    data=json.dumps(
                        {
                            "model": os.environ.get("OPENAI_MODEL", "gpt-4o-mini"),
                            "messages": [{"role": "user", "content": prompt}],
                            "max_tokens": 120,
                            "temperature": 0.2,
                        }
                    ).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": f"Bearer {api_key}",
                    },
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=8) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                    return payload["choices"][0]["message"]["content"].strip()
            except (urllib.error.URLError, KeyError, TimeoutError, ValueError):
                pass

        service = incident.get("service", metrics.get("service", "target-service"))
        err_rate = metrics.get("error_rate_pct", 0)
        p99 = metrics.get("p99_latency_ms", 0)
        rec = metrics.get("recommendation", "rollback")
        return (
            f"Service '{service}' shows elevated error rate ({err_rate}%) and p99 latency ({p99}ms) "
            f"matching incident '{incident.get('id', 'N/A')}'. Recommending '{rec}' to restore SLA."
        )


class TriageAgent:
    """Agent 1: Discovers matching incidents and relevant SRE runbooks via read-only MCP tools."""

    name = "TriageAgent"

    def run(self, state: Dict[str, Any], mcp: InProcessMCPClient) -> Dict[str, Any]:
        goal = state.get("goal", "")
        keyword = ""
        for candidate in ("checkout-api", "auth-gateway", "billing-worker", "INC-1042", "INC-1041", "INC-1039"):
            if candidate.lower() in goal.lower():
                keyword = candidate
                break

        incidents_res = mcp.call_tool("query_incidents", {"keyword": keyword} if keyword else {})
        incidents: List[Dict[str, Any]] = incidents_res.get("incidents", [])
        if not incidents:
            incidents = mcp.call_tool("query_incidents", {}).get("incidents", [])

        open_incidents = [i for i in incidents if i.get("status") != "RESOLVED"]
        target_incident = open_incidents[0] if open_incidents else (incidents[0] if incidents else None)

        query_term = target_incident["service"] if target_incident else (keyword or "rollback")
        runbooks_res = mcp.call_tool("search_runbooks", {"query": query_term})

        state["triage"] = {
            "selected_incident": target_incident,
            "matched_runbooks": runbooks_res.get("runbooks", []),
            "mcp_tools_called": ["query_incidents", "search_runbooks"],
        }
        return state


class DiagnosticAgent:
    """Agent 2: Runs live service diagnostics and prepares a structured remediation proposal."""

    name = "DiagnosticAgent"

    def run(self, state: Dict[str, Any], mcp: InProcessMCPClient) -> Dict[str, Any]:
        triage = state.get("triage", {})
        incident = triage.get("selected_incident") or {
            "id": "INC-CUSTOM",
            "service": "checkout-api",
            "severity": "SEV-2",
            "summary": state.get("goal", "Service degradation investigation"),
        }
        service = incident.get("service", "checkout-api")
        metrics = mcp.call_tool("run_diagnostics", {"service": service})
        diagnosis_summary = LLMReasoner.summarize_diagnosis(
            state.get("goal", ""), incident, metrics
        )

        recommended_action = metrics.get("recommendation", "scale_replicas")
        if recommended_action == "none":
            recommended_action = "flush_pool"

        state["diagnosis"] = {
            "service": service,
            "metrics": metrics,
            "summary": diagnosis_summary,
            "recommended_action": recommended_action,
            "target_version": metrics.get("previous_stable", "previous-stable"),
            "mcp_tools_called": ["run_diagnostics"],
        }
        return state


class RemediationAgent:
    """Agent 3: Proposes a CRITICAL MCP remediation action (gated by HITL approval)."""

    name = "RemediationAgent"

    def run(self, state: Dict[str, Any], mcp: InProcessMCPClient) -> Dict[str, Any]:
        # If already executed after HITL approval, advance cleanly
        if state.get("remediation_result"):
            return state

        incident = state.get("triage", {}).get("selected_incident") or {"id": "INC-CUSTOM"}
        diag = state.get("diagnosis", {})
        action = diag.get("recommended_action", "rollback")
        service = diag.get("service", "checkout-api")
        target_version = diag.get("target_version", "previous-stable")

        state["pending_tool_call"] = {
            "agent_name": self.name,
            "tool_name": "execute_remediation",
            "tool_args": {
                "incident_id": incident["id"],
                "service": service,
                "action": action,
                "target_version": target_version,
            },
            "rationale": diag.get(
                "summary",
                f"Execute '{action}' on '{service}' to resolve incident {incident['id']}.",
            ),
            "result_key": "remediation_result",
        }
        return state


class AuditCloserAgent:
    """Agent 4: Proposes closing the incident ticket via HIGH-risk MCP mutation (gated by HITL)."""

    name = "AuditCloserAgent"

    def run(self, state: Dict[str, Any], mcp: InProcessMCPClient) -> Dict[str, Any]:
        if state.get("closure_result"):
            return state

        incident = state.get("triage", {}).get("selected_incident") or {"id": "INC-CUSTOM"}
        remediation = state.get("remediation_result", {})
        summary = remediation.get("summary", "Verified stability metrics after remediation.")

        state["pending_tool_call"] = {
            "agent_name": self.name,
            "tool_name": "update_incident_status",
            "tool_args": {
                "incident_id": incident["id"],
                "status": "RESOLVED",
                "resolution_notes": f"Resolved via AgentFlow-MCP. {summary}",
            },
            "rationale": f"Mark incident {incident['id']} as RESOLVED in operational database after verified remediation.",
            "result_key": "closure_result",
        }
        return state
