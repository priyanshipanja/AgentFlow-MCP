"""SQLite persistence layer for workflows, HITL checkpoints, traces, and operational data."""

import json
import os
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

DEFAULT_DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "agentflow.db",
)


def utc_now_iso() -> str:
    """Return an ISO-8601 UTC timestamp string."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class WorkflowStore:
    """Thread-safe SQLite repository for AgentFlow-MCP state and MCP domain data."""

    def __init__(self, db_path: str = DEFAULT_DB_PATH) -> None:
        self.db_path = db_path
        self._lock = threading.RLock()
        self.init_schema()

    @contextmanager
    def _connect(self):
        with self._lock:
            conn = sqlite3.connect(self.db_path, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def init_schema(self) -> None:
        """Create tables and pre-seed initial operational incidents and runbooks."""
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS workflows (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    goal TEXT NOT NULL,
                    workflow_type TEXT NOT NULL DEFAULT 'incident_response',
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    current_node TEXT NOT NULL DEFAULT 'START',
                    state_json TEXT NOT NULL DEFAULT '{}',
                    step_count INTEGER NOT NULL DEFAULT 0,
                    max_steps INTEGER NOT NULL DEFAULT 15,
                    error_message TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS checkpoints (
                    id TEXT PRIMARY KEY,
                    workflow_id TEXT NOT NULL,
                    node_name TEXT NOT NULL,
                    agent_name TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    tool_args_json TEXT NOT NULL,
                    risk_level TEXT NOT NULL,
                    rationale TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    reviewer_comment TEXT,
                    created_at TEXT NOT NULL,
                    resolved_at TEXT,
                    FOREIGN KEY (workflow_id) REFERENCES workflows(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS execution_traces (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    workflow_id TEXT NOT NULL,
                    step_index INTEGER NOT NULL,
                    agent_name TEXT NOT NULL,
                    node_name TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    duration_ms INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (workflow_id) REFERENCES workflows(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS incidents (
                    id TEXT PRIMARY KEY,
                    service TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'OPEN',
                    summary TEXT NOT NULL,
                    resolution_notes TEXT,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS knowledge_base (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    tags TEXT NOT NULL,
                    content TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS remediation_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    incident_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    target_service TEXT NOT NULL,
                    executed_by TEXT NOT NULL,
                    result TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )

            count = conn.execute("SELECT COUNT(*) FROM incidents").fetchone()[0]
            if count == 0:
                now = utc_now_iso()
                conn.executemany(
                    """
                    INSERT INTO incidents (id, service, severity, status, summary, resolution_notes, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            "INC-1042",
                            "checkout-api",
                            "SEV-1",
                            "OPEN",
                            "Elevated HTTP 504 gateway timeouts and Redis connection pool exhaustion after v2.18.4 deploy.",
                            None,
                            now,
                        ),
                        (
                            "INC-1041",
                            "auth-gateway",
                            "SEV-2",
                            "INVESTIGATING",
                            "Intermittent JWT signature verification latency spike in ap-south-1 edge cluster.",
                            None,
                            now,
                        ),
                        (
                            "INC-1039",
                            "billing-worker",
                            "SEV-3",
                            "RESOLVED",
                            "Dead-letter queue backlog on Stripe invoice webhook retries.",
                            "Scaled worker replicas from 2 to 6 and replayed DLQ messages safely.",
                            now,
                        ),
                    ],
                )

                conn.executemany(
                    """
                    INSERT INTO knowledge_base (id, title, tags, content, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            "RB-01",
                            "Checkout API 504 & Redis Pool Saturation Runbook",
                            "checkout-api,redis,timeout,504,rollback",
                            (
                                "1. Verify Redis active connections and p99 latency via diagnostics.\n"
                                "2. If pool utilization > 90% immediately after a release, initiate rolling rollback to prior stable image.\n"
                                "3. Flush stale connection locks and verify error rate drops below 0.5% before closing incident."
                            ),
                            now,
                        ),
                        (
                            "RB-02",
                            "Auth Gateway JWT Cache & Edge Failover Runbook",
                            "auth-gateway,jwt,latency,failover",
                            (
                                "1. Inspect JWKS key cache hit ratio on regional edge nodes.\n"
                                "2. Trigger non-destructive JWKS cache warm-up or shift 25% traffic to fallback POP."
                            ),
                            now,
                        ),
                        (
                            "RB-03",
                            "Billing Worker DLQ Replay Procedure",
                            "billing-worker,dlq,stripe,webhooks",
                            (
                                "1. Confirm idempotency keys are enforced before replaying failed Stripe events.\n"
                                "2. Scale consumer pods gradually to prevent upstream rate limits."
                            ),
                            now,
                        ),
                    ],
                )

    # ------------------------------------------------------------------
    # Workflow CRUD
    # ------------------------------------------------------------------
    def create_workflow(
        self,
        title: str,
        goal: str,
        workflow_type: str = "incident_response",
        max_steps: int = 15,
        initial_state: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        wf_id = f"wf-{uuid.uuid4().hex[:10]}"
        now = utc_now_iso()
        state = initial_state or {}
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO workflows (id, title, goal, workflow_type, status, current_node, state_json, step_count, max_steps, created_at, updated_at)
                VALUES (?, ?, ?, ?, 'PENDING', 'START', ?, 0, ?, ?, ?)
                """,
                (wf_id, title, goal, workflow_type, json.dumps(state), max_steps, now, now),
            )
        return self.get_workflow(wf_id)  # type: ignore[return-value]

    def get_workflow(self, workflow_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM workflows WHERE id = ?", (workflow_id,)).fetchone()
            return self._decode_workflow(row) if row else None

    def list_workflows(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM workflows ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
            return [self._decode_workflow(r) for r in rows]

    def update_workflow(
        self,
        workflow_id: str,
        *,
        status: Optional[str] = None,
        current_node: Optional[str] = None,
        state: Optional[Dict[str, Any]] = None,
        step_count: Optional[int] = None,
        error_message: Optional[str] = None,
    ) -> Dict[str, Any]:
        fields = ["updated_at = ?"]
        params: List[Any] = [utc_now_iso()]

        if status is not None:
            fields.append("status = ?")
            params.append(status)
        if current_node is not None:
            fields.append("current_node = ?")
            params.append(current_node)
        if state is not None:
            fields.append("state_json = ?")
            params.append(json.dumps(state))
        if step_count is not None:
            fields.append("step_count = ?")
            params.append(step_count)
        if error_message is not None:
            fields.append("error_message = ?")
            params.append(error_message)

        params.append(workflow_id)
        with self._connect() as conn:
            conn.execute(f"UPDATE workflows SET {', '.join(fields)} WHERE id = ?", params)
        return self.get_workflow(workflow_id)  # type: ignore[return-value]

    # ------------------------------------------------------------------
    # HITL Checkpoint CRUD
    # ------------------------------------------------------------------
    def create_checkpoint(
        self,
        workflow_id: str,
        node_name: str,
        agent_name: str,
        tool_name: str,
        tool_args: Dict[str, Any],
        risk_level: str,
        rationale: str,
    ) -> Dict[str, Any]:
        cp_id = f"cp-{uuid.uuid4().hex[:10]}"
        now = utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO checkpoints (id, workflow_id, node_name, agent_name, tool_name, tool_args_json, risk_level, rationale, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?)
                """,
                (
                    cp_id,
                    workflow_id,
                    node_name,
                    agent_name,
                    tool_name,
                    json.dumps(tool_args),
                    risk_level,
                    rationale,
                    now,
                ),
            )
        return self.get_checkpoint(cp_id)  # type: ignore[return-value]

    def get_checkpoint(self, checkpoint_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM checkpoints WHERE id = ?", (checkpoint_id,)).fetchone()
            return self._decode_checkpoint(row) if row else None

    def list_checkpoints(
        self, workflow_id: Optional[str] = None, status: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        clauses = []
        params: List[Any] = []
        if workflow_id:
            clauses.append("workflow_id = ?")
            params.append(workflow_id)
        if status:
            clauses.append("status = ?")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM checkpoints {where} ORDER BY created_at DESC", params
            ).fetchall()
            return [self._decode_checkpoint(r) for r in rows]

    def resolve_checkpoint(
        self,
        checkpoint_id: str,
        decision: str,
        reviewer_comment: str = "",
        modified_args: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        now = utc_now_iso()
        with self._connect() as conn:
            if modified_args is not None:
                conn.execute(
                    """
                    UPDATE checkpoints
                    SET status = ?, reviewer_comment = ?, tool_args_json = ?, resolved_at = ?
                    WHERE id = ?
                    """,
                    (decision, reviewer_comment, json.dumps(modified_args), now, checkpoint_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE checkpoints
                    SET status = ?, reviewer_comment = ?, resolved_at = ?
                    WHERE id = ?
                    """,
                    (decision, reviewer_comment, now, checkpoint_id),
                )
        return self.get_checkpoint(checkpoint_id)  # type: ignore[return-value]

    # ------------------------------------------------------------------
    # Execution Trace Observability
    # ------------------------------------------------------------------
    def append_trace(
        self,
        workflow_id: str,
        step_index: int,
        agent_name: str,
        node_name: str,
        event_type: str,
        payload: Dict[str, Any],
        duration_ms: int = 0,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO execution_traces (workflow_id, step_index, agent_name, node_name, event_type, payload_json, duration_ms, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    workflow_id,
                    step_index,
                    agent_name,
                    node_name,
                    event_type,
                    json.dumps(payload),
                    duration_ms,
                    utc_now_iso(),
                ),
            )

    def get_traces(self, workflow_id: str) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM execution_traces WHERE workflow_id = ? ORDER BY id ASC",
                (workflow_id,),
            ).fetchall()
            return [self._decode_trace(r) for r in rows]

    # ------------------------------------------------------------------
    # MCP Operational Domain Operations
    # ------------------------------------------------------------------
    def query_incidents(
        self, severity: Optional[str] = None, status: Optional[str] = None, keyword: str = ""
    ) -> List[Dict[str, Any]]:
        clauses = []
        params: List[Any] = []
        if severity:
            clauses.append("UPPER(severity) = UPPER(?)")
            params.append(severity)
        if status:
            clauses.append("UPPER(status) = UPPER(?)")
            params.append(status)
        if keyword:
            clauses.append("(LOWER(service) LIKE ? OR LOWER(summary) LIKE ? OR LOWER(id) LIKE ?)")
            kw = f"%{keyword.lower()}%"
            params.extend([kw, kw, kw])
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(f"SELECT * FROM incidents {where} ORDER BY id DESC", params).fetchall()
            return [dict(r) for r in rows]

    def update_incident(
        self, incident_id: str, status: str, resolution_notes: str = ""
    ) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE incidents
                SET status = ?, resolution_notes = ?, updated_at = ?
                WHERE id = ?
                """,
                (status.upper(), resolution_notes, utc_now_iso(), incident_id),
            )
            row = conn.execute("SELECT * FROM incidents WHERE id = ?", (incident_id,)).fetchone()
            return dict(row) if row else None

    def search_runbooks(self, query: str = "") -> List[Dict[str, Any]]:
        with self._connect() as conn:
            if not query.strip():
                rows = conn.execute("SELECT * FROM knowledge_base ORDER BY id ASC").fetchall()
            else:
                tokens = [t.strip().lower() for t in query.split() if len(t.strip()) >= 2]
                if not tokens:
                    rows = conn.execute("SELECT * FROM knowledge_base ORDER BY id ASC").fetchall()
                else:
                    all_rows = conn.execute("SELECT * FROM knowledge_base ORDER BY id ASC").fetchall()
                    scored = []
                    for r in all_rows:
                        haystack = f"{r['title']} {r['tags']} {r['content']}".lower()
                        score = sum(1 for tok in tokens if tok in haystack)
                        if score > 0:
                            scored.append((score, r))
                    scored.sort(key=lambda item: item[0], reverse=True)
                    rows = [r for _, r in scored]
            return [dict(r) for r in rows]

    def upsert_runbook(self, title: str, tags: str, content: str) -> Dict[str, Any]:
        rb_id = f"RB-{uuid.uuid4().hex[:6].upper()}"
        now = utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO knowledge_base (id, title, tags, content, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (rb_id, title, tags, content, now),
            )
            row = conn.execute("SELECT * FROM knowledge_base WHERE id = ?", (rb_id,)).fetchone()
            return dict(row)

    def record_remediation(
        self, incident_id: str, action: str, target_service: str, executed_by: str, result: str
    ) -> Dict[str, Any]:
        now = utc_now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO remediation_audit (incident_id, action, target_service, executed_by, result, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (incident_id, action, target_service, executed_by, result, now),
            )
            row = conn.execute(
                "SELECT * FROM remediation_audit WHERE id = ?", (cur.lastrowid,)
            ).fetchone()
            return dict(row)

    def list_remediations(self, limit: int = 20) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM remediation_audit ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Row Decoders
    # ------------------------------------------------------------------
    @staticmethod
    def _decode_workflow(row: sqlite3.Row) -> Dict[str, Any]:
        data = dict(row)
        data["state"] = json.loads(data.pop("state_json") or "{}")
        return data

    @staticmethod
    def _decode_checkpoint(row: sqlite3.Row) -> Dict[str, Any]:
        data = dict(row)
        data["tool_args"] = json.loads(data.pop("tool_args_json") or "{}")
        return data

    @staticmethod
    def _decode_trace(row: sqlite3.Row) -> Dict[str, Any]:
        data = dict(row)
        data["payload"] = json.loads(data.pop("payload_json") or "{}")
        return data
