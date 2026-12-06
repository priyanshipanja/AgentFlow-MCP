# AgentFlow-MCP – Multi-Agent Workflow Engine with Human-in-the-Loop & MCP

![Python](https://img.shields.io/badge/Python-3.11%20%7C%203.13-3776AB?style=flat-square&logo=python&logoColor=white)
![MCP](https://img.shields.io/badge/Protocol-MCP%20JSON--RPC%202.0-22d3ee?style=flat-square)
![HITL](https://img.shields.io/badge/Safety-Human--in--the--Loop%20Gates-f59e0b?style=flat-square)
![SQLite](https://img.shields.io/badge/Persistence-SQLite%20WAL-003B57?style=flat-square&logo=sqlite&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-Ready-2496ED?style=flat-square&logo=docker&logoColor=white)

**AgentFlow-MCP** is a stateful multi-agent orchestration engine built around the **Model Context Protocol (MCP)** and **Human-in-the-Loop (HITL)** safety checkpoints. Multiple specialized agents collaborate across a directed state graph, discover and invoke schema-validated MCP tools over JSON-RPC 2.0, and automatically suspend execution whenever a high-risk mutation requires human review (`Approve`, `Modify Arguments & Approve`, or `Reject`).

Runs with **zero external runtime dependencies** using Python 3's standard library and SQLite (with WAL mode), plus optional OpenAI synthesis when `OPENAI_API_KEY` is provided.

---

## Architecture

```mermaid
flowchart LR
    U[User / API Goal] --> SG[StateGraph Orchestrator]
    SG --> A1[1. TriageAgent]
    A1 -->|query_incidents / search_runbooks| MCP[(Enterprise Ops MCP Server)]
    A1 --> A2[2. DiagnosticAgent]
    A2 -->|run_diagnostics| MCP
    A2 -->|DEGRADED| A3[3. RemediationAgent]
    A2 -->|HEALTHY| END((END))
    A3 -->|CRITICAL Risk Gate| HITL1{Human-in-the-Loop Checkpoint}
    HITL1 -->|REJECTED| REJ((Halted / Rejected))
    HITL1 -->|APPROVED or MODIFIED| MCP
    HITL1 --> A4[4. AuditCloserAgent]
    A4 -->|HIGH Risk Gate| HITL2{Human-in-the-Loop Checkpoint}
    HITL2 -->|APPROVED| MCP
    HITL2 --> END
```

---

## Key Features

- **Stateful DAG / State-Graph Engine (`src/engine/graph.py`):**
  - Declarative node registration, conditional routing edges, cycle/max-step budget guardrails (`max_steps`), and per-step execution timing.
  - Persistent SQLite state (`agentflow.db`) allows paused workflows to survive restarts and resume deterministically.
- **Authentic Model Context Protocol (MCP) Implementation (`src/mcp/`):**
  - Implements JSON-RPC 2.0 `initialize`, `notifications/initialized`, `ping`, `tools/list`, `tools/call`, `resources/list`, and `resources/read`.
  - Dual transport support: **in-process / HTTP (`POST /mcp`)** and **standalone `stdio` subprocess** (`python -m src.mcp.server`).
  - JSON Schema argument validation and tool risk annotations (`LOW`, `MEDIUM`, `HIGH`, `CRITICAL`).
- **Human-in-the-Loop (HITL) Checkpointing:**
  - Automatically pauses execution before `HIGH` or `CRITICAL` MCP tool calls (`execute_remediation`, `update_incident_status`, `publish_postmortem`).
  - Reviewers can **Approve**, **Modify & Approve** (editing the MCP tool arguments in real time), or **Reject** to halt safely without mutating production records.
- **4 Specialized Autonomous Agents (`src/agents/roles.py`):**
  - `TriageAgent`, `DiagnosticAgent`, `RemediationAgent`, and `AuditCloserAgent` with optional OpenAI integration and offline heuristic mode.
- **Interactive Control Plane UI (`web/`):**
  - Live State-Graph step highlighter, HITL JSON payload editor, MCP schema explorer, operational incidents viewer, and chronological observability trace logs.

---

## MCP Tools Exposed

| Tool Name | Risk Level | Access | Description |
|---|---|---|---|
| `query_incidents` | `LOW` | Read-Only | Query incidents by severity, status, or keyword |
| `search_runbooks` | `LOW` | Read-Only | Search SRE knowledge base runbooks |
| `run_diagnostics` | `MEDIUM` | Read-Only | Inspect live latency, error rate, and pool saturation |
| `execute_remediation` | `CRITICAL` | **HITL Gated** | Execute rollback, replica scaling, cache warm-up, or pool flush |
| `update_incident_status` | `HIGH` | **HITL Gated** | Mutate incident ticket status and resolution notes |
| `publish_postmortem` | `HIGH` | **HITL Gated** | Publish a new runbook/postmortem into the knowledge base |

---

## Project Structure

```
AgentFlow-MCP/
├── src/
│   ├── agents/
│   │   └── roles.py          # Triage, Diagnostic, Remediation & AuditCloser agents
│   ├── api/
│   │   └── server.py         # Threaded HTTP Control Plane & /mcp JSON-RPC gateway
│   ├── engine/
│   │   └── graph.py          # StateGraph orchestrator, HITL gate & trace logger
│   ├── mcp/
│   │   ├── protocol.py       # JSON-RPC 2.0 helpers, schemas & risk annotations
│   │   ├── server.py         # Enterprise Ops MCP Server (stdio & in-process)
│   │   └── client.py         # InProcessMCPClient & StdioMCPClient
│   ├── storage/
│   │   └── store.py          # SQLite WAL persistence for workflows, checkpoints & ops DB
│   └── app.py                # Application entrypoint
├── web/
│   ├── css/style.css         # Control Plane UI styles
│   ├── js/app.js             # Live graph, HITL editor & trace viewer
│   └── index.html            # Single-page Control Plane dashboard
├── tests/
│   ├── test_mcp.py           # MCP handshake, schema validation & stdio tests
│   ├── test_workflow_hitl.py # Multi-gate HITL modify/reject & cycle guardrail tests
│   └── test_api_e2e.py       # Full HTTP REST & /mcp end-to-end tests
├── Dockerfile
├── docker-compose.yml
└── .github/workflows/ci.yml
```

---

## Getting Started

### 1. Run Locally
```bash
git clone https://github.com/priyanshipanja/AgentFlow-MCP.git
cd AgentFlow-MCP
python -m src.app
```
Open `http://127.0.0.1:8090` in your browser.

*(Optional)* Set `OPENAI_API_KEY` if you want live LLM-generated diagnostic summaries; otherwise the built-in heuristic planner runs automatically with zero API keys needed.

### 2. Run as a Standalone MCP Server (stdio)
```bash
python -m src.mcp.server
```

### 3. Run via Docker
```bash
docker compose up --build
```

### 4. Run Automated Tests
```bash
python -m unittest discover -s tests -v
```

---

## API Overview

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/overview` | Aggregate counts for workflows, pending HITL gates, and MCP tools |
| `POST` | `/api/workflows` | Launch a new multi-agent workflow run |
| `GET` | `/api/workflows/<id>` | Fetch workflow state, HITL checkpoints, and execution traces |
| `GET` | `/api/checkpoints` | List all HITL checkpoints (filterable by `?status=PENDING`) |
| `POST` | `/api/checkpoints/<id>/decision` | Submit `APPROVED`, `MODIFIED`, or `REJECTED` decision |
| `GET` | `/api/mcp/tools` | Inspect discovered MCP tools and resources |
| `POST` | `/mcp` | Raw JSON-RPC 2.0 MCP endpoint |

---

## License

MIT © [Priyanshi Panja](https://github.com/priyanshipanja)
