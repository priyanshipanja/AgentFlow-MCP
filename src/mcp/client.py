"""MCP Client supporting in-process and stdio JSON-RPC 2.0 tool discovery and invocation."""

import json
import subprocess
import sys
from typing import Any, Dict, List, Optional

from src.mcp.protocol import GATED_RISK_LEVELS, MCP_PROTOCOL_VERSION, RISK_LOW
from src.mcp.server import EnterpriseOpsMCPServer


class MCPError(RuntimeError):
    """Raised when an MCP JSON-RPC call fails."""


class InProcessMCPClient:
    """JSON-RPC 2.0 MCP Client backed by an in-process EnterpriseOpsMCPServer."""

    def __init__(self, server: Optional[EnterpriseOpsMCPServer] = None) -> None:
        self.server = server or EnterpriseOpsMCPServer()
        self._req_seq = 0
        self._initialized = False
        self._tools_cache: Dict[str, Dict[str, Any]] = {}

    def _next_id(self) -> int:
        self._req_seq += 1
        return self._req_seq

    def _rpc(self, method: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        req = {
            "jsonrpc": "2.0",
            "id": self._next_id(),
            "method": method,
            "params": params or {},
        }
        resp = self.server.handle_request(req) or {}
        if "error" in resp:
            err = resp["error"]
            raise MCPError(f"MCP error {err.get('code')}: {err.get('message')}")
        return resp.get("result", {})

    def initialize(self) -> Dict[str, Any]:
        if not self._initialized:
            info = self._rpc(
                "initialize",
                {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "clientInfo": {"name": "AgentFlow-Orchestrator", "version": "1.0.0"},
                    "capabilities": {},
                },
            )
            self.server.handle_request(
                {"jsonrpc": "2.0", "method": "notifications/initialized"}
            )
            self._initialized = True
            self.list_tools(refresh=True)
            return info
        return {}

    def list_tools(self, refresh: bool = False) -> List[Dict[str, Any]]:
        if not self._initialized:
            self.initialize()
        if refresh or not self._tools_cache:
            res = self._rpc("tools/list")
            self._tools_cache = {t["name"]: t for t in res.get("tools", [])}
        return list(self._tools_cache.values())

    def get_tool_risk(self, tool_name: str) -> str:
        tools = {t["name"]: t for t in self.list_tools()}
        tool = tools.get(tool_name)
        if not tool:
            return RISK_LOW
        return tool.get("annotations", {}).get("riskLevel", RISK_LOW)

    def requires_approval(self, tool_name: str) -> bool:
        return self.get_tool_risk(tool_name) in GATED_RISK_LEVELS

    def call_tool(self, name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        if not self._initialized:
            self.initialize()
        result = self._rpc("tools/call", {"name": name, "arguments": arguments})
        if "structuredContent" in result:
            return result["structuredContent"]
        content = result.get("content", [])
        if content and content[0].get("type") == "text":
            return json.loads(content[0]["text"])
        return result

    def list_resources(self) -> List[Dict[str, Any]]:
        if not self._initialized:
            self.initialize()
        return self._rpc("resources/list").get("resources", [])

    def read_resource(self, uri: str) -> Any:
        if not self._initialized:
            self.initialize()
        res = self._rpc("resources/read", {"uri": uri})
        contents = res.get("contents", [])
        if contents:
            return json.loads(contents[0]["text"])
        return None


class StdioMCPClient:
    """JSON-RPC 2.0 MCP Client spawning an external MCP server subprocess over stdio."""

    def __init__(self, command: Optional[List[str]] = None) -> None:
        self.command = command or [sys.executable, "-m", "src.mcp.server"]
        self._proc: Optional[subprocess.Popen] = None
        self._req_seq = 0

    def __enter__(self) -> "StdioMCPClient":
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def start(self) -> Dict[str, Any]:
        self._proc = subprocess.Popen(
            self.command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        return self.rpc(
            "initialize",
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "clientInfo": {"name": "AgentFlow-Stdio-Client", "version": "1.0.0"},
                "capabilities": {},
            },
        )

    def rpc(self, method: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        if not self._proc or not self._proc.stdin or not self._proc.stdout:
            raise MCPError("Stdio MCP process is not running.")
        self._req_seq += 1
        req = {
            "jsonrpc": "2.0",
            "id": self._req_seq,
            "method": method,
            "params": params or {},
        }
        self._proc.stdin.write(json.dumps(req) + "\n")
        self._proc.stdin.flush()
        line = self._proc.stdout.readline()
        if not line:
            raise MCPError("MCP stdio server closed stream unexpectedly.")
        resp = json.loads(line)
        if "error" in resp:
            raise MCPError(f"MCP error {resp['error'].get('code')}: {resp['error'].get('message')}")
        return resp.get("result", {})

    def close(self) -> None:
        if self._proc:
            for stream in (self._proc.stdin, self._proc.stdout, self._proc.stderr):
                if stream:
                    try:
                        stream.close()
                    except OSError:
                        pass
            self._proc.terminate()
            self._proc.wait(timeout=5)
            self._proc = None
