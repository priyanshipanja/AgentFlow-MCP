"""Application entry point for AgentFlow-MCP Control Plane."""

import os
import sys

from src.api.server import create_server


def main() -> None:
    host = os.environ.get("AGENTFLOW_HOST", "127.0.0.1")
    port = int(os.environ.get("AGENTFLOW_PORT", "8090"))
    server = create_server(host=host, port=port)
    print("=" * 64)
    print(f"AgentFlow-MCP Control Plane running at http://{host}:{port}")
    print(f"MCP JSON-RPC endpoint active at http://{host}:{port}/mcp")
    print("Press Ctrl+C to shut down.")
    print("=" * 64)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down AgentFlow-MCP...")
        server.server_close()
        sys.exit(0)


if __name__ == "__main__":
    main()
