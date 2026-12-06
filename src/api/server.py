"""Threaded HTTP Control Plane & MCP JSON-RPC Gateway."""

import json
import os
import re
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Optional

from src.engine.graph import build_incident_response_graph
from src.mcp.client import InProcessMCPClient
from src.mcp.server import EnterpriseOpsMCPServer
from src.storage.store import WorkflowStore

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
WEB_DIR = os.path.join(ROOT_DIR, "web")


class ControlPlaneContext:
    """Holds shared thread-safe store, MCP server/client, and graph builder."""

    def __init__(self, db_path: Optional[str] = None) -> None:
        self.store = WorkflowStore(db_path=db_path) if db_path else WorkflowStore()
        self.mcp_server = EnterpriseOpsMCPServer(store=self.store)
        self.mcp_client = InProcessMCPClient(server=self.mcp_server)
        self.mcp_client.initialize()
        self.graph = build_incident_response_graph(store=self.store, mcp_client=self.mcp_client)


def make_handler(ctx: ControlPlaneContext, web_dir: str = WEB_DIR):
    """Create a request handler bound to a ControlPlaneContext."""

    class AgentFlowHTTPHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            # Keep server stdout clean; silence per-request access spam during tests.
            pass

        def end_headers(self) -> None:
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            super().end_headers()

        def do_OPTIONS(self) -> None:
            self.send_response(204)
            self.end_headers()

        def _read_json(self) -> Dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0:
                return {}
            raw = self.rfile.read(length).decode("utf-8")
            try:
                return json.loads(raw)
            except json.JSONDecodeError:
                return {}

        def _send_json(self, data: Any, status: int = 200) -> None:
            body = json.dumps(data).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _serve_static(self, rel_path: str) -> None:
            safe_rel = os.path.normpath(rel_path.lstrip("/"))
            if safe_rel.startswith(".."):
                self.send_error(403, "Forbidden")
                return
            file_path = os.path.join(web_dir, safe_rel)
            if not os.path.isfile(file_path):
                self.send_error(404, "Not Found")
                return

            ctype = "text/plain; charset=utf-8"
            if file_path.endswith(".html"):
                ctype = "text/html; charset=utf-8"
            elif file_path.endswith(".css"):
                ctype = "text/css; charset=utf-8"
            elif file_path.endswith(".js"):
                ctype = "application/javascript; charset=utf-8"
            elif file_path.endswith(".json"):
                ctype = "application/json; charset=utf-8"

            with open(file_path, "rb") as fh:
                content = fh.read()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            query = urllib.parse.parse_qs(parsed.query)

            if path == "/api/overview":
                workflows = ctx.store.list_workflows(limit=100)
                pending_cps = ctx.store.list_checkpoints(status="PENDING")
                incidents = ctx.store.query_incidents()
                open_inc = [i for i in incidents if i["status"] != "RESOLVED"]
                remediations = ctx.store.list_remediations()
                self._send_json(
                    {
                        "total_workflows": len(workflows),
                        "awaiting_approval": len(pending_cps),
                        "completed_workflows": sum(1 for w in workflows if w["status"] == "COMPLETED"),
                        "rejected_workflows": sum(1 for w in workflows if w["status"] == "REJECTED"),
                        "mcp_tools_count": len(ctx.mcp_client.list_tools()),
                        "open_incidents": len(open_inc),
                        "remediations_executed": len(remediations),
                    }
                )
                return

            if path == "/api/workflows":
                self._send_json({"workflows": ctx.store.list_workflows()})
                return

            m_wf = re.fullmatch(r"/api/workflows/([a-zA-Z0-9_-]+)", path)
            if m_wf:
                wf_id = m_wf.group(1)
                try:
                    bundle = ctx.graph.get_workflow_bundle(wf_id)
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, status=404)
                    return
                self._send_json(bundle)
                return

            if path == "/api/checkpoints":
                status_filter = query.get("status", [None])[0]
                self._send_json({"checkpoints": ctx.store.list_checkpoints(status=status_filter)})
                return

            if path == "/api/mcp/tools":
                self._send_json(
                    {
                        "tools": ctx.mcp_client.list_tools(),
                        "resources": ctx.mcp_client.list_resources(),
                    }
                )
                return

            if path == "/api/incidents":
                self._send_json(
                    {
                        "incidents": ctx.store.query_incidents(),
                        "remediations": ctx.store.list_remediations(),
                    }
                )
                return

            if path == "/" or path == "":
                self._serve_static("index.html")
                return

            self._serve_static(path)

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            body = self._read_json()

            if path == "/mcp":
                resp = ctx.mcp_server.handle_request(body)
                if resp is None:
                    self.send_response(204)
                    self.end_headers()
                    return
                self._send_json(resp)
                return

            if path == "/api/workflows":
                goal = str(body.get("goal", "")).strip()
                if not goal:
                    self._send_json({"error": "Workflow 'goal' is required."}, status=400)
                    return
                title = str(body.get("title", "")).strip() or goal[:60]
                max_steps = int(body.get("max_steps", 15))
                bundle = ctx.graph.start_workflow(title=title, goal=goal, max_steps=max_steps)
                self._send_json(bundle, status=201)
                return

            m_cp = re.fullmatch(r"/api/checkpoints/([a-zA-Z0-9_-]+)/decision", path)
            if m_cp:
                cp_id = m_cp.group(1)
                decision = str(body.get("decision", "")).strip()
                comment = str(body.get("comment", "")).strip()
                modified_args = body.get("modified_args")
                try:
                    bundle = ctx.graph.resume_checkpoint(
                        checkpoint_id=cp_id,
                        decision=decision,
                        reviewer_comment=comment,
                        modified_args=modified_args,
                    )
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, status=400)
                    return
                self._send_json(bundle)
                return

            self._send_json({"error": "Endpoint not found"}, status=404)

    return AgentFlowHTTPHandler


def create_server(
    host: str = "127.0.0.1", port: int = 8090, db_path: Optional[str] = None
) -> ThreadingHTTPServer:
    """Create a configured ThreadingHTTPServer instance."""
    ctx = ControlPlaneContext(db_path=db_path)
    handler = make_handler(ctx)
    return ThreadingHTTPServer((host, port), handler)
