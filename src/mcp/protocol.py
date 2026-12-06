"""Model Context Protocol (MCP) JSON-RPC 2.0 primitives and schema helpers."""

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

MCP_PROTOCOL_VERSION = "2024-11-05"

RISK_LOW = "LOW"
RISK_MEDIUM = "MEDIUM"
RISK_HIGH = "HIGH"
RISK_CRITICAL = "CRITICAL"

GATED_RISK_LEVELS = {RISK_HIGH, RISK_CRITICAL}


@dataclass
class MCPTool:
    """Represents a discoverable MCP tool with JSON Schema & risk annotations."""

    name: str
    description: str
    input_schema: Dict[str, Any]
    risk_level: str = RISK_LOW
    read_only: bool = True
    handler: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = field(
        default=None, repr=False
    )

    def to_mcp_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.input_schema,
            "annotations": {
                "readOnlyHint": self.read_only,
                "destructiveHint": not self.read_only,
                "riskLevel": self.risk_level,
            },
        }


@dataclass
class MCPResource:
    """Represents a read-only MCP resource URI."""

    uri: str
    name: str
    description: str
    mime_type: str = "application/json"

    def to_mcp_dict(self) -> Dict[str, Any]:
        return {
            "uri": self.uri,
            "name": self.name,
            "description": self.description,
            "mimeType": self.mime_type,
        }


def jsonrpc_result(req_id: Any, result: Dict[str, Any]) -> Dict[str, Any]:
    """Build a JSON-RPC 2.0 success response."""
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def jsonrpc_error(req_id: Any, code: int, message: str, data: Any = None) -> Dict[str, Any]:
    """Build a JSON-RPC 2.0 error response."""
    err: Dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


def validate_against_schema(args: Dict[str, Any], schema: Dict[str, Any]) -> Optional[str]:
    """Validate tool arguments against required fields and basic JSON Schema types."""
    if not isinstance(args, dict):
        return "Arguments must be a JSON object."

    required = schema.get("required", [])
    for key in required:
        if key not in args or args[key] in (None, ""):
            return f"Missing required parameter: '{key}'."

    properties = schema.get("properties", {})
    type_map = {
        "string": str,
        "integer": int,
        "number": (int, float),
        "boolean": bool,
        "object": dict,
        "array": list,
    }
    for key, val in args.items():
        if key in properties and val is not None:
            expected_type = properties[key].get("type")
            if expected_type in type_map:
                if expected_type == "integer" and isinstance(val, bool):
                    return f"Parameter '{key}' must be integer, got bool."
                if not isinstance(val, type_map[expected_type]):
                    return f"Parameter '{key}' expected {expected_type}, got {type(val).__name__}."
            enum_vals = properties[key].get("enum")
            if enum_vals and val not in enum_vals:
                return f"Parameter '{key}' must be one of {enum_vals}, got '{val}'."
    return None
