(function () {
  let selectedWorkflowId = null;

  const navBtns = document.querySelectorAll(".nav-btn");
  const tabPanels = document.querySelectorAll(".tab-panel");

  navBtns.forEach((btn) => {
    btn.addEventListener("click", () => {
      navBtns.forEach((b) => b.classList.remove("active"));
      tabPanels.forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      document.getElementById(`tab-${btn.dataset.tab}`).classList.add("active");
      refreshAll();
    });
  });

  document.querySelectorAll(".btn-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      document.getElementById("goal-input").value = chip.dataset.goal;
    });
  });

  document.getElementById("btn-refresh").addEventListener("click", refreshAll);

  document.getElementById("launch-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const goalEl = document.getElementById("goal-input");
    const goal = goalEl.value.trim();
    if (!goal) return;

    const res = await fetch("/api/workflows", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ goal }),
    });
    const bundle = await res.json();
    if (bundle.workflow) {
      selectedWorkflowId = bundle.workflow.id;
      goalEl.value = "";
      renderInspector(bundle);
      refreshAll();
    }
  });

  async function refreshAll() {
    await Promise.all([
      loadOverview(),
      loadWorkflows(),
      loadCheckpoints(),
      loadMcpTools(),
      loadIncidents(),
    ]);
    if (selectedWorkflowId) {
      const res = await fetch(`/api/workflows/${selectedWorkflowId}`);
      if (res.ok) {
        renderInspector(await res.json());
      }
    }
  }

  async function loadOverview() {
    const data = await (await fetch("/api/overview")).json();
    document.getElementById("kpi-total").textContent = data.total_workflows;
    document.getElementById("kpi-pending").textContent = data.awaiting_approval;
    document.getElementById("kpi-completed").textContent = data.completed_workflows;
    document.getElementById("kpi-tools").textContent = data.mcp_tools_count;
    document.getElementById("nav-pending-pill").textContent = data.awaiting_approval;
  }

  async function loadWorkflows() {
    const data = await (await fetch("/api/workflows")).json();
    const list = document.getElementById("workflows-list");
    list.innerHTML = "";
    const runs = data.workflows || [];
    if (!selectedWorkflowId && runs.length > 0) {
      selectedWorkflowId = runs[0].id;
    }

    runs.forEach((wf) => {
      const div = document.createElement("div");
      div.className = `run-item ${wf.id === selectedWorkflowId ? "selected" : ""}`;
      div.innerHTML = `
        <div class="run-item-top">
          <strong>${escapeHtml(wf.id)}</strong>
          <span class="status-badge status-${wf.status}">${wf.status}</span>
        </div>
        <div class="run-item-goal">${escapeHtml(wf.goal)}</div>
      `;
      div.addEventListener("click", async () => {
        selectedWorkflowId = wf.id;
        const bundle = await (await fetch(`/api/workflows/${wf.id}`)).json();
        renderInspector(bundle);
        loadWorkflows();
      });
      list.appendChild(div);
    });
  }

  function renderInspector(bundle) {
    const wf = bundle.workflow;
    const cps = bundle.checkpoints || [];
    const traces = bundle.traces || [];

    document.getElementById("inspector-title").textContent = `${wf.id}: ${wf.title}`;
    const badge = document.getElementById("inspector-status");
    badge.className = `status-badge status-${wf.status}`;
    badge.textContent = wf.status;

    const order = ["triage", "diagnose", "remediate", "close_incident", "__END__"];
    const curIdx = order.indexOf(wf.current_node);
    document.querySelectorAll("#graph-strip .graph-node").forEach((nodeEl) => {
      nodeEl.classList.remove("done", "active-paused");
      const nIdx = order.indexOf(nodeEl.dataset.node);
      if (wf.status === "COMPLETED") {
        nodeEl.classList.add("done");
      } else if (nIdx < curIdx) {
        nodeEl.classList.add("done");
      } else if (nIdx === curIdx && wf.status === "AWAITING_APPROVAL") {
        nodeEl.classList.add("active-paused");
      }
    });

    const pendingCp = cps.find((c) => c.status === "PENDING");
    const hitlBox = document.getElementById("hitl-gate-box");
    if (pendingCp) {
      hitlBox.classList.remove("hidden");
      hitlBox.innerHTML = `
        <h4>HITL Safety Gate Triggered (${pendingCp.risk_level} RISK)</h4>
        <p class="muted"><strong>Agent:</strong> ${escapeHtml(pendingCp.agent_name)} | <strong>MCP Tool:</strong> <code>${escapeHtml(pendingCp.tool_name)}</code></p>
        <p style="margin-top:6px; font-size:12px;">${escapeHtml(pendingCp.rationale)}</p>
        <label class="muted" style="display:block; margin-top:8px;">Editable MCP Arguments (JSON):</label>
        <textarea id="cp-args-editor">${escapeHtml(JSON.stringify(pendingCp.tool_args, null, 2))}</textarea>
        <div class="hitl-actions">
          <input id="cp-comment-input" type="text" placeholder="Reviewer comment (optional)...">
          <button class="btn-approve" data-decision="APPROVED">Approve</button>
          <button class="btn-modify" data-decision="MODIFIED">Modify &amp; Approve</button>
          <button class="btn-reject" data-decision="REJECTED">Reject</button>
        </div>
      `;

      hitlBox.querySelectorAll("button[data-decision]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const decision = btn.dataset.decision;
          const comment = document.getElementById("cp-comment-input").value.trim();
          let modifiedArgs = null;
          if (decision === "MODIFIED") {
            try {
              modifiedArgs = JSON.parse(document.getElementById("cp-args-editor").value);
            } catch (err) {
              alert("Invalid JSON in modified arguments: " + err.message);
              return;
            }
          }
          const resp = await fetch(`/api/checkpoints/${pendingCp.id}/decision`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ decision, comment, modified_args: modifiedArgs }),
          });
          const updated = await resp.json();
          if (!resp.ok) {
            alert(updated.error || "Decision failed");
            return;
          }
          renderInspector(updated);
          refreshAll();
        });
      });
    } else {
      hitlBox.classList.add("hidden");
      hitlBox.innerHTML = "";
    }

    const diag = wf.state.diagnosis;
    const rem = wf.state.remediation_result;
    const stateBox = document.getElementById("state-preview");
    stateBox.innerHTML = `
      <p><strong>Current Node:</strong> <code>${escapeHtml(wf.current_node)}</code> | <strong>Steps:</strong> ${wf.step_count}/${wf.max_steps}</p>
      ${diag ? `<p style="margin-top:6px;"><strong>Diagnosis:</strong> ${escapeHtml(diag.summary)}</p>` : ""}
      ${rem ? `<p style="margin-top:6px; color:var(--green);"><strong>Remediation Output:</strong> ${escapeHtml(rem.summary)}</p>` : ""}
      ${wf.error_message ? `<p style="margin-top:6px; color:var(--red);"><strong>Halted:</strong> ${escapeHtml(wf.error_message)}</p>` : ""}
    `;

    const timeline = document.getElementById("trace-timeline");
    timeline.innerHTML = "";
    traces.forEach((tr) => {
      const item = document.createElement("div");
      item.className = "trace-item";
      item.innerHTML = `
        <div class="trace-item-head">
          <span>Step ${tr.step_index} · <strong>${escapeHtml(tr.agent_name)}</strong> (${escapeHtml(tr.event_type)})</span>
          <span class="muted">${tr.duration_ms} ms</span>
        </div>
        <div class="muted">${escapeHtml(JSON.stringify(tr.payload))}</div>
      `;
      timeline.appendChild(item);
    });
  }

  async function loadCheckpoints() {
    const data = await (await fetch("/api/checkpoints")).json();
    const container = document.getElementById("all-checkpoints-list");
    container.innerHTML = "";
    const cps = data.checkpoints || [];
    if (cps.length === 0) {
      container.innerHTML = `<p class="muted">No HITL checkpoints created yet. Start a workflow to trigger safety gates.</p>`;
      return;
    }
    cps.forEach((c) => {
      const div = document.createElement("div");
      div.className = "run-item";
      div.innerHTML = `
        <div class="run-item-top">
          <strong>${escapeHtml(c.id)} · ${escapeHtml(c.tool_name)} (${escapeHtml(c.risk_level)})</strong>
          <span class="status-badge status-${c.status}">${c.status}</span>
        </div>
        <div class="muted">${escapeHtml(c.rationale)}</div>
      `;
      container.appendChild(div);
    });
  }

  async function loadMcpTools() {
    const data = await (await fetch("/api/mcp/tools")).json();
    const grid = document.getElementById("mcp-tools-list");
    grid.innerHTML = "";
    (data.tools || []).forEach((t) => {
      const card = document.createElement("div");
      card.className = "tool-card";
      const risk = (t.annotations && t.annotations.riskLevel) || "LOW";
      card.innerHTML = `
        <div class="run-item-top">
          <strong>${escapeHtml(t.name)}</strong>
          <span class="status-badge">${escapeHtml(risk)} RISK</span>
        </div>
        <p class="muted">${escapeHtml(t.description)}</p>
        <pre>${escapeHtml(JSON.stringify(t.inputSchema, null, 2))}</pre>
      `;
      grid.appendChild(card);
    });
  }

  async function loadIncidents() {
    const data = await (await fetch("/api/incidents")).json();
    const tbody = document.getElementById("incidents-tbody");
    tbody.innerHTML = "";
    (data.incidents || []).forEach((inc) => {
      const tr = document.createElement("tr");
      tr.innerHTML = `
        <td><strong>${escapeHtml(inc.id)}</strong></td>
        <td><code>${escapeHtml(inc.service)}</code></td>
        <td>${escapeHtml(inc.severity)}</td>
        <td><span class="status-badge status-${inc.status}">${escapeHtml(inc.status)}</span></td>
        <td>${escapeHtml(inc.summary)}</td>
        <td class="muted">${escapeHtml(inc.resolution_notes || "—")}</td>
      `;
      tbody.appendChild(tr);
    });
  }

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;");
  }

  refreshAll();
})();
