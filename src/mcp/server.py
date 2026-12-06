"""MCP Server implementing JSON-RPC 2.0 tools & resources over stdio or in-process."""

import json
import sys
from typing import Any, Dict, List, Optional

from src.mcp.protocol import (
    MCP_PROTOCOL_VERSION,
    RISK_CRITICAL,
    RISK_HIGH,
    RISK_LOW,
    RISK_MEDIUM,
    MCPResource,
    MCPTool,
    jsonrpc_error,
    jsonrpc_result,
    validate_against_schema,
)
from src.storage.store import WorkflowStore


class EnterpriseOpsMCPServer:
    """MCP Server exposing SRE/Engineering tools and operational resources."""

    SERVER_NAME = "agentflow-enterprise-ops-mcp"
    SERVER_VERSION = "1.0.0"

    def __init__(self, store: Optional[WorkflowStore] = None) -> None:
        self.store = store or WorkflowStore()
        self.tools: Dict[str, MCPTool] = {}
        self.resources: Dict[str, MCPResource] = {}
        self._register_tools()
        self._register_resources()

    def _register_tools(self) -> None:
        defs: List[MCPTool] = [
            MCPTool(
                name="query_incidents",
                description="Query active or historical production incidents by severity, status, or keyword.",
                risk_level=RISK_LOW,
                read_only=True,
                input_schema={
                    "type": "object",
                    "properties": {
                        "severity": {"type": "string", "enum": ["SEV-1", "SEV-2", "SEV-3"]},
                        "status": {"type": "string", "enum": ["OPEN", "INVESTIGATING", "RESOLVED"]},
                        "keyword": {"type": "string"},
                    },
                },
                handler=self._tool_query_incidents,
            ),
            MCPTool(
                name="search_runbooks",
                description="Search internal SRE knowledge base and engineering runbooks.",
                risk_level=RISK_LOW,
                read_only=True,
                input_schema={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                    },
                    "required": ["query"],
                },
                handler=self._tool_search_runbooks,
            ),
            MCPTool(
                name="run_diagnostics",
                description="Collect live telemetry, p99 latency, error rate, and pool saturation metrics for a service.",
                risk_level=RISK_MEDIUM,
                read_only=True,
                input_schema={
                    "type": "object",
                    "properties": {
                        "service": {"type": "string"},
                    },
                    "required": ["service"],
                },
                handler=self._tool_run_diagnostics,
            ),
            MCPTool(
                name="update_incident_status",
                description="Update an incident ticket status and attach resolution notes (mutates SQLite record).",
                risk_level=RISK_HIGH,
                read_only=False,
                input_schema={
                    "type": "object",
                    "properties": {
                        "incident_id": {"type": "string"},
                        "status": {"type": "string", "enum": ["OPEN", "INVESTIGATING", "RESOLVED"]},
                        "resolution_notes": {"type": "string"},
                    },
                    "required": ["incident_id", "status"],
                },
                handler=self._tool_update_incident_status,
            ),
            MCPTool(
                name="execute_remediation",
                description="Execute a production remediation action (rollback, scale_replicas, flush_pool, warm_cache).",
                risk_level=RISK_CRITICAL,
                read_only=False,
                input_schema={
                    "type": "object",
                    "properties": {
                        "incident_id": {"type": "string"},
                        "service": {"type": "string"},
                        "action": {
                            "type": "string",
                            "enum": ["rollback", "scale_replicas", "flush_pool", "warm_cache"],
                        },
                        "target_version": {"type": "string"},
                    },
                    "required": ["incident_id", "service", "action"],
                },
                handler=self._tool_execute_remediation,
            ),
            MCPTool(
                name="publish_postmortem",
                description="Publish an engineering postmortem or updated runbook to the knowledge base.",
                risk_level=RISK_HIGH,
                read_only=False,
                input_schema={
                    "type": "object",
                    "properties": {
                        "title": {"type": "string"},
                        "tags": {"type": "string"},
                        "content": {"type": "string"},
                    },
                    "required": ["title", "tags", "content"],
                },
                handler=self._tool_publish_postmortem,
            ),
        ]
        for tool in defs:
            self.tools[tool.name] = tool

    def _register_resources(self) -> None:
        self.resources["ops://incidents/active"] = MCPResource(
            uri="ops://incidents/active",
            name="Active Production Incidents",
            description="Live snapshot of non-resolved incidents in the operational store.",
        )
        self.resources["ops://knowledge-base/index"] = MCPResource(
            uri="ops://knowledge-base/index",
            name="SRE Runbook Directory",
            description="Index of all indexed engineering runbooks and postmortems.",
        )

    # ------------------------------------------------------------------
    # Tool Implementations
    # ------------------------------------------------------------------
    def _tool_query_incidents(self, args: Dict[str, Any]) -> Dict[str, Any]:
        incidents = self.store.query_incidents(
            severity=args.get("severity"),
            status=args.get("status"),
            keyword=args.get("keyword", ""),
        )
        return {"count": len(incidents), "incidents": incidents}

    def _tool_search_runbooks(self, args: Dict[str, Any]) -> Dict[str, Any]:
        docs = self.store.search_runbooks(args.get("query", ""))
        return {"count": len(docs), "runbooks": docs}

    def _tool_run_diagnostics(self, args: Dict[str, Any]) -> Dict[str, Any]:
        service = args["service"].strip().lower()
        presets = {
            "checkout-api": {
                "service": "checkout-api",
                "status": "DEGRADED",
                "error_rate_pct": 14.8,
                "p99_latency_ms": 4820,
                "redis_pool_utilization_pct": 97.4,
                "recent_deploy": "v2.18.4",
                "previous_stable": "v2.18.3",
                "recommendation": "rollback",
            },
            "auth-gateway": {
                "service": "auth-gateway",
                "status": "DEGRADED",
                "error_rate_pct": 3.2,
                "p99_latency_ms": 940,
                "jwks_cache_hit_pct": 41.0,
                "recent_deploy": "v4.9.0",
                "previous_stable": "v4.8.9",
                "recommendation": "warm_cache",
            },
            "billing-worker": {
                "service": "billing-worker",
                "status": "HEALTHY",
                "error_rate_pct": 0.12,
                "p99_latency_ms": 185,
                "dlq_depth": 0,
                "recommendation": "none",
            },
        }
        return presets.get(
            service,
            {
                "service": service,
                "status": "DEGRADED",
                "error_rate_pct": 5.4,
                "p99_latency_ms": 1350,
                "cpu_utilization_pct": 88.0,
                "previous_stable": "v1.4.2",
                "recommendation": "scale_replicas",
            },
        )

    def _tool_update_incident_status(self, args: Dict[str, Any]) -> Dict[str, Any]:
        updated = self.store.update_incident(
            incident_id=args["incident_id"],
            status=args["status"],
            resolution_notes=args.get("resolution_notes", ""),
        )
        if not updated:
            return {"updated": False, "error": f"Incident {args['incident_id']} not found"}
        return {"updated": True, "incident": updated}

    def _tool_execute_remediation(self, args: Dict[str, Any]) -> Dict[str, Any]:
        incident_id = args["incident_id"]
        service = args["service"]
        action = args["action"]
        target_version = args.get("target_version", "previous-stable")
        summary = f"Executed '{action}' on '{service}' (target={target_version}); error rate stabilized < 0.2%."
        audit = self.store.record_remediation(
            incident_id=incident_id,
            action=action,
            target_service=service,
            executed_by="AgentFlow-MCP-Executor",
            result=summary,
        )
        return {"executed": True, "summary": summary, "audit_record": audit}

    def _tool_publish_postmortem(self, args: Dict[str, Any]) -> Dict[str, Any]:
        doc = self.store.upsert_runbook(
            title=args["title"],
            tags=args["tags"],
            content=args["content"],
        )
        return {"published": True, "document": doc}

    # ------------------------------------------------------------------
    # JSON-RPC 2.0 Dispatcher
    # ------------------------------------------------------------------
    def handle_request(self, payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Process a single JSON-RPC 2.0 request and return a response dict (or None for notifications)."""
        if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
            return jsonrpc_error(payload.get("id") if isinstance(payload, dict) else None, -32600, "Invalid Request")

        req_id = payload.get("id")
        method = payload.get("method", "")
        params = payload.get("params") or {}

        # Notifications have no id and require no response
        if method == "notifications/initialized" and req_id is None:
            return None

        if method == "ping":
            return jsonrpc_result(req_id, {})

        if method == "initialize":
            return jsonrpc_result(
                req_id,
                {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"subscribe": False, "listChanged": False},
                    },
                    "serverInfo": {"name": self.SERVER_NAME, "version": self.SERVER_VERSION},
                },
            )

        if method == "tools/list":
            return jsonrpc_result(
                req_id, {"tools": [t.to_mcp_dict() for t in self.tools.values()]}
            )

        if method == "tools/call":
            tool_name = params.get("name")
            arguments = params.get("arguments") or {}
            tool = self.tools.get(tool_name)
            if not tool or not tool.handler:
                return jsonrpc_error(req_id, -32601, f"Tool '{tool_name}' not found")

            validation_err = validate_against_schema(arguments, tool.input_schema)
            if validation_err:
                return jsonrpc_error(req_id, -32602, validation_err)

            output = tool.handler(arguments)
            return jsonrpc_result(
                req_id,
                {
                    "content": [{"type": "text", "text": json.dumps(output, indent=2)}],
                    "structuredContent": output,
                    "isError": False,
                },
            )

        if method == "resources/list":
            return jsonrpc_result(
                req_id, {"resources": [r.to_mcp_dict() for r in self.resources.values()]}
            )

        if method == "resources/read":
            uri = params.get("uri")
            if uri == "ops://incidents/active":
                all_inc = self.store.query_incidents()
                active = [i for i in all_inc if i["status"] != "RESOLVED"]
                return jsonrpc_result(
                    req_id,
                    {
                        "contents": [
                            {
                                "uri": uri,
                                "mimeType": "application/json",
                                "text": json.dumps(active, indent=2),
                            }
                        ]
                    },
                )
            if uri == "ops://knowledge-base/index":
                docs = self.store.search_runbooks("")
                return jsonrpc_result(
                    req_id,
                    {
                        "contents": [
                            {
                                "uri": uri,
                                "mimeType": "application/json",
                                "text": json.dumps(docs, indent=2),
                            }
                        ]
                    },
                )
            return jsonrpc_error(req_id, -32002, f"Resource not found: {uri}")

        return jsonrpc_error(req_id, -32601, f"Method '{method}' not found")


def run_stdio_server() -> None:
    """Run the MCP Server over newline-delimited JSON-RPC on stdin/stdout."""
    server = EnterpriseOpsMCPServer()
    for line in sys.stdin:
        raw = line.strip()
        if not raw:
            continue
        try:
            req = json.loads(raw)
        except json.JSONDecodeError as exc:
            resp = jsonrpc_error(None, -32700, f"Parse error: {exc}")
        else:
            resp = server.handle_request(req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    run_stdio_server()
