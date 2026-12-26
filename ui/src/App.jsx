import React, { useCallback, useEffect, useMemo, useState } from "react";
import { callMcpTool, discoverMcpTools, fetchActors, resetFixtures } from "./api.js";

const STATUS_FILTERS = ["All", "Pending", "Approved", "Rejected", "Paid"];
const ROLE_ORDER = ["worker", "manager", "finance"];
const ROLE_META = {
  worker: { label: "Case Worker", desc: "Read all org records & create Pending requests" },
  manager: { label: "Program Manager", desc: "Read all org records, approve or reject Pending requests" },
  finance: { label: "Finance Officer", desc: "Read all org records & record payment for Approved requests" },
};

function formatUsd(cents) {
  if (typeof cents !== "number" || Number.isNaN(cents)) return "$0.00";
  return (cents / 100).toLocaleString("en-US", {
    style: "currency",
    currency: "USD",
  });
}

function makeClientKey() {
  return `ui-${Math.random().toString(36).slice(2, 8)}-${Date.now().toString(36).slice(-4)}`;
}

export default function App() {
  const [actors, setActors] = useState([]);
  const [dbPath, setDbPath] = useState("");
  const [selectedOrg, setSelectedOrg] = useState("cb");
  const [selectedRole, setSelectedRole] = useState("worker");
  const [testRbacMode, setTestRbacMode] = useState(false);

  const [participants, setParticipants] = useState([]);
  const [funds, setFunds] = useState([]);
  const [activeFundId, setActiveFundId] = useState("");
  const [summary, setSummary] = useState(null);
  const [requests, setRequests] = useState([]);
  const [statusFilter, setStatusFilter] = useState("All");

  const [formParticipantId, setFormParticipantId] = useState("");
  const [formFundId, setFormFundId] = useState("");
  const [formPurpose, setFormPurpose] = useState("House rent");
  const [formAmountCents, setFormAmountCents] = useState("30000");
  const [formClientKey, setFormClientKey] = useState(makeClientKey);

  const [busy, setBusy] = useState(false);
  const [banner, setBanner] = useState(null);
  const [callLog, setCallLog] = useState([]);
  const [expandedLogId, setExpandedLogId] = useState(null);
  const [toolsModal, setToolsModal] = useState(null);

  const activeActor = useMemo(() => {
    return (
      actors.find((a) => a.org_id === selectedOrg && a.role === selectedRole) ||
      actors[0] ||
      null
    );
  }, [actors, selectedOrg, selectedRole]);

  const orgs = useMemo(() => {
    const map = new Map();
    for (const a of actors) {
      if (!map.has(a.org_id)) map.set(a.org_id, a.org_name);
    }
    return Array.from(map.entries()).map(([id, name]) => ({ id, name }));
  }, [actors]);

  const appendLog = useCallback((entry) => {
    const item = {
      id: `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
      timestamp: new Date().toLocaleTimeString(),
      ...entry,
    };
    setCallLog((prev) => [item, ...prev].slice(0, 60));
  }, []);

  const invoke = useCallback(
    async (tool, args = {}, overrideStaffId = null) => {
      const staffId = overrideStaffId || activeActor?.staff_id;
      if (!staffId) return null;
      const result = await callMcpTool(staffId, tool, args);
      appendLog(result);
      return result;
    },
    [activeActor, appendLog]
  );

  const loadWorkspace = useCallback(
    async (actor, filterStatus = statusFilter, preferredFundId = "") => {
      if (!actor) return;
      setBusy(true);
      try {
        const reqArgs = filterStatus === "All" ? {} : { status: filterStatus };
        const [pRes, fRes, rRes] = await Promise.all([
          invoke("list_participants", {}, actor.staff_id),
          invoke("list_funds", {}, actor.staff_id),
          invoke("list_requests", reqArgs, actor.staff_id),
        ]);

        if (pRes?.response?.ok) {
          const plist = pRes.response.data.participants || [];
          setParticipants(plist);
          setFormParticipantId((cur) =>
            plist.some((p) => p.id === cur) ? cur : plist[0]?.id || ""
          );
        } else if (pRes?.response?.error) {
          setBanner({ kind: "error", title: pRes.response.error.code, text: pRes.response.error.message });
        }

        let targetFund = "";
        if (fRes?.response?.ok) {
          const flist = fRes.response.data.funds || [];
          setFunds(flist);
          targetFund =
            (preferredFundId && flist.some((f) => f.id === preferredFundId) && preferredFundId) ||
            flist[0]?.id ||
            "";
          setActiveFundId(targetFund);
          setFormFundId((cur) => (flist.some((f) => f.id === cur) ? cur : targetFund));
        }

        if (rRes?.response?.ok) {
          setRequests(rRes.response.data.requests || []);
        }

        if (targetFund) {
          const sRes = await invoke("get_fund_summary", { fund_id: targetFund }, actor.staff_id);
          if (sRes?.response?.ok) {
            setSummary(sRes.response.data);
          }
        } else {
          setSummary(null);
        }
      } catch (err) {
        setBanner({ kind: "error", title: "NETWORK_ERROR", text: String(err.message || err) });
      } finally {
        setBusy(false);
      }
    },
    [invoke, statusFilter]
  );

  useEffect(() => {
    fetchActors()
      .then((data) => {
        setActors(data.actors || []);
        setDbPath(data.db_path || "");
        if (!data.db_exists) {
          setBanner({
            kind: "error",
            title: "DB_MISSING",
            text: "Local database not found. Click 'Reset Fixtures' to initialize synthetic data.",
          });
        }
      })
      .catch((err) => {
        setBanner({ kind: "error", title: "INIT_ERROR", text: String(err.message || err) });
      });
  }, []);

  useEffect(() => {
    if (activeActor) {
      loadWorkspace(activeActor, statusFilter, activeFundId);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeActor?.staff_id]);

  const handleStatusFilter = async (nextStatus) => {
    setStatusFilter(nextStatus);
    if (!activeActor) return;
    setBusy(true);
    try {
      const reqArgs = nextStatus === "All" ? {} : { status: nextStatus };
      const res = await invoke("list_requests", reqArgs);
      if (res?.response?.ok) {
        setRequests(res.response.data.requests || []);
      }
    } finally {
      setBusy(false);
    }
  };

  const handleFundSelect = async (fundId) => {
    setActiveFundId(fundId);
    if (!activeActor || !fundId) return;
    const res = await invoke("get_fund_summary", { fund_id: fundId });
    if (res?.response?.ok) {
      setSummary(res.response.data);
    }
  };

  const handleCreateRequest = async (e) => {
    e.preventDefault();
    if (!activeActor) return;
    const parsedAmount = Number(formAmountCents);
    const amountPayload =
      formAmountCents.trim() !== "" && Number.isFinite(parsedAmount)
        ? parsedAmount
        : formAmountCents;

    setBusy(true);
    setBanner(null);
    try {
      const res = await invoke("create_request", {
        participant_id: formParticipantId,
        fund_id: formFundId,
        purpose: formPurpose,
        amount_cents: amountPayload,
        client_key: formClientKey,
      });
      if (res?.response?.ok) {
        const rec = res.response.data;
        setBanner({
          kind: "success",
          title: `create_request (${rec.status})`,
          text: `Request ${rec.id.slice(0, 8)}… for ${formatUsd(rec.amount_cents)} (${rec.purpose}) returned status ${rec.status}.`,
        });
        await loadWorkspace(activeActor, statusFilter, formFundId);
      } else if (res?.response?.error) {
        setBanner({
          kind: "error",
          title: `${res.response.error.code} (isError=true)`,
          text: res.response.error.message,
        });
      }
    } finally {
      setBusy(false);
    }
  };

  const handleRowAction = async (tool, requestId) => {
    if (!activeActor) return;
    setBusy(true);
    setBanner(null);
    try {
      const res = await invoke(tool, { request_id: requestId });
      if (res?.response?.ok) {
        const rec = res.response.data;
        setBanner({
          kind: "success",
          title: `${tool} → ${rec.status}`,
          text: `Request ${rec.id.slice(0, 8)}… transitioned to ${rec.status}. Balances refreshed from MCP.`,
        });
        await loadWorkspace(activeActor, statusFilter, activeFundId);
      } else if (res?.response?.error) {
        setBanner({
          kind: "error",
          title: `${res.response.error.code} (isError=true)`,
          text: res.response.error.message,
        });
      }
    } finally {
      setBusy(false);
    }
  };

  const handleReset = async () => {
    if (!window.confirm("Reset local fixture database? All current requests will be cleared.")) {
      return;
    }
    setBusy(true);
    setBanner(null);
    try {
      await resetFixtures();
      setFormClientKey(makeClientKey());
      setStatusFilter("All");
      setBanner({
        kind: "success",
        title: "FIXTURES_RESET",
        text: "Database re-initialized with Community Bridge ($10,000.00) and River Aid ($500.00).",
      });
      await loadWorkspace(activeActor, "All", "");
    } catch (err) {
      setBanner({ kind: "error", title: "RESET_ERROR", text: String(err.message || err) });
    } finally {
      setBusy(false);
    }
  };

  const handleDiscoverTools = async () => {
    if (!activeActor) return;
    setBusy(true);
    try {
      const data = await discoverMcpTools(activeActor.staff_id);
      setToolsModal(data);
    } catch (err) {
      setBanner({ kind: "error", title: "DISCOVERY_ERROR", text: String(err.message || err) });
    } finally {
      setBusy(false);
    }
  };

  const participantNameById = useMemo(() => {
    const m = {};
    for (const p of participants) m[p.id] = p.name;
    return m;
  }, [participants]);

  const canCreate = activeActor?.role === "worker";
  const canDecide = activeActor?.role === "manager";
  const canPay = activeActor?.role === "finance";

  const committedPct =
    summary && summary.allocation_cents > 0
      ? (summary.committed_cents / summary.allocation_cents) * 100
      : 0;
  const paidPct =
    summary && summary.allocation_cents > 0
      ? (summary.paid_cents / summary.allocation_cents) * 100
      : 0;
  const availablePct = Math.max(0, 100 - committedPct - paidPct);

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <div className="brand-mark">CB</div>
          <div>
            <h1>Community Bridge</h1>
            <p>Emergency Assistance Funding · Live MCP Review Console</p>
          </div>
        </div>

        <div className="topbar-controls">
          <label className="toggle">
            <input
              type="checkbox"
              checked={testRbacMode}
              onChange={(e) => setTestRbacMode(e.target.checked)}
            />
            <span>Test RBAC / State Errors</span>
          </label>
          <button className="btn btn-ghost" onClick={handleDiscoverTools} disabled={busy || !activeActor}>
            Discover Tools (9)
          </button>
          <button className="btn btn-danger-outline" onClick={handleReset} disabled={busy}>
            Reset Fixtures
          </button>
        </div>
      </header>

      <section className="actor-bar">
        <div className="actor-group">
          <span className="actor-label">Organization</span>
          <div className="segmented">
            {orgs.map((org) => (
              <button
                key={org.id}
                className={`seg-btn ${selectedOrg === org.id ? "active" : ""}`}
                onClick={() => setSelectedOrg(org.id)}
              >
                {org.name}
              </button>
            ))}
          </div>
        </div>

        <div className="actor-group">
          <span className="actor-label">Active Role</span>
          <div className="segmented">
            {ROLE_ORDER.map((role) => (
              <button
                key={role}
                className={`seg-btn role-${role} ${selectedRole === role ? "active" : ""}`}
                onClick={() => setSelectedRole(role)}
              >
                {ROLE_META[role].label}
              </button>
            ))}
          </div>
        </div>

        {activeActor && (
          <div className="actor-pill">
            <code>STAFF_ID={activeActor.staff_id}</code>
            <span>{ROLE_META[activeActor.role].desc}</span>
          </div>
        )}
      </section>

      {banner && (
        <div className={`banner banner-${banner.kind}`}>
          <div>
            <strong>{banner.title}</strong> — {banner.text}
          </div>
          <button className="banner-close" onClick={() => setBanner(null)}>
            ×
          </button>
        </div>
      )}

      <section className="summary-section">
        <div className="summary-cards">
          <div className="stat-card">
            <span className="stat-label">Allocation</span>
            <strong className="stat-value">
              {summary ? formatUsd(summary.allocation_cents) : "—"}
            </strong>
            <span className="stat-sub">
              {summary ? `${summary.allocation_cents.toLocaleString()} cents` : "Select fund"}
            </span>
          </div>
          <div className="stat-card committed">
            <span className="stat-label">Committed (Approved)</span>
            <strong className="stat-value">
              {summary ? formatUsd(summary.committed_cents) : "—"}
            </strong>
            <span className="stat-sub">
              {summary ? `${summary.committed_cents.toLocaleString()} cents` : ""}
            </span>
          </div>
          <div className="stat-card paid">
            <span className="stat-label">Paid</span>
            <strong className="stat-value">
              {summary ? formatUsd(summary.paid_cents) : "—"}
            </strong>
            <span className="stat-sub">
              {summary ? `${summary.paid_cents.toLocaleString()} cents` : ""}
            </span>
          </div>
          <div className="stat-card available">
            <span className="stat-label">Available</span>
            <strong className="stat-value">
              {summary ? formatUsd(summary.available_cents) : "—"}
            </strong>
            <span className="stat-sub">
              {summary ? `${summary.available_cents.toLocaleString()} cents` : ""}
            </span>
          </div>
        </div>

        {summary && (
          <div className="fund-bar-wrap">
            <div className="fund-bar">
              <div className="seg-paid" style={{ width: `${paidPct}%` }} title={`Paid: ${formatUsd(summary.paid_cents)}`} />
              <div
                className="seg-committed"
                style={{ width: `${committedPct}%` }}
                title={`Committed: ${formatUsd(summary.committed_cents)}`}
              />
              <div
                className="seg-available"
                style={{ width: `${availablePct}%` }}
                title={`Available: ${formatUsd(summary.available_cents)}`}
              />
            </div>
            <div className="fund-legend">
              <span><i className="dot paid" /> Paid</span>
              <span><i className="dot committed" /> Committed</span>
              <span><i className="dot available" /> Available</span>
              <span className="legend-right">
                Fund: <strong>{summary.fund_id}</strong> ({summary.currency})
              </span>
            </div>
          </div>
        )}
      </section>

      <main className="workspace-grid">
        <div className="left-col">
          <div className="card">
            <div className="card-header">
              <h2>Create Request</h2>
              <span className={`role-tag ${canCreate ? "ok" : "locked"}`}>
                {canCreate ? "Worker Allowed" : "Worker Only"}
              </span>
            </div>
            <form onSubmit={handleCreateRequest} className="form">
              <label>
                Participant
                <select
                  value={formParticipantId}
                  onChange={(e) => setFormParticipantId(e.target.value)}
                >
                  {participants.map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.name} ({p.id})
                    </option>
                  ))}
                </select>
              </label>

              <label>
                Fund
                <select value={formFundId} onChange={(e) => setFormFundId(e.target.value)}>
                  {funds.map((f) => (
                    <option key={f.id} value={f.id}>
                      {f.name} ({f.id}) — {formatUsd(f.allocation_cents)}
                    </option>
                  ))}
                </select>
              </label>

              <label>
                Purpose
                <input
                  type="text"
                  value={formPurpose}
                  onChange={(e) => setFormPurpose(e.target.value)}
                  placeholder="House rent"
                />
              </label>

              <label>
                Amount (USD cents)
                <div className="inline-field">
                  <input
                    type="text"
                    value={formAmountCents}
                    onChange={(e) => setFormAmountCents(e.target.value)}
                    placeholder="30000"
                  />
                  <span className="hint-usd">
                    {/^\d+$/.test(formAmountCents.trim())
                      ? formatUsd(Number(formAmountCents.trim()))
                      : "invalid"}
                  </span>
                </div>
              </label>

              <label>
                Client Key (idempotency)
                <div className="inline-field">
                  <input
                    type="text"
                    value={formClientKey}
                    onChange={(e) => setFormClientKey(e.target.value)}
                  />
                  <button
                    type="button"
                    className="btn btn-sm btn-ghost"
                    onClick={() => setFormClientKey(makeClientKey())}
                  >
                    New Key
                  </button>
                </div>
              </label>

              <button
                type="submit"
                className="btn btn-primary"
                disabled={busy || (!canCreate && !testRbacMode)}
                title={!canCreate && !testRbacMode ? "Switch to Case Worker or enable Test RBAC" : ""}
              >
                {canCreate ? "Submit Pending Request" : "Attempt Create (Expect FORBIDDEN)"}
              </button>
            </form>
          </div>

          <div className="card">
            <div className="card-header">
              <h2>Scoped Directory</h2>
              <span className="muted">{activeActor?.org_name}</span>
            </div>
            <div className="dir-section">
              <h3>Participants ({participants.length})</h3>
              <div className="chip-list">
                {participants.map((p) => (
                  <span key={p.id} className="chip">
                    <strong>{p.name}</strong> <code>{p.id}</code>
                  </span>
                ))}
              </div>
            </div>
            <div className="dir-section">
              <h3>Funds ({funds.length})</h3>
              {funds.map((f) => (
                <button
                  key={f.id}
                  className={`fund-item ${activeFundId === f.id ? "active" : ""}`}
                  onClick={() => handleFundSelect(f.id)}
                >
                  <div>
                    <strong>{f.name}</strong>
                    <code>{f.id}</code>
                  </div>
                  <span>{formatUsd(f.allocation_cents)}</span>
                </button>
              ))}
            </div>
          </div>
        </div>

        <div className="right-col">
          <div className="card">
            <div className="card-header">
              <h2>Assistance Requests</h2>
              <button
                className="btn btn-sm btn-ghost"
                onClick={() => loadWorkspace(activeActor, statusFilter, activeFundId)}
                disabled={busy}
              >
                Refresh
              </button>
            </div>

            <div className="filter-tabs">
              {STATUS_FILTERS.map((st) => (
                <button
                  key={st}
                  className={`tab ${statusFilter === st ? "active" : ""}`}
                  onClick={() => handleStatusFilter(st)}
                >
                  {st}
                </button>
              ))}
            </div>

            {requests.length === 0 ? (
              <div className="empty-state">
                No <strong>{statusFilter === "All" ? "" : statusFilter}</strong> requests for{" "}
                {activeActor?.org_name}. Create one as Case Worker to see the full Pending →
                Approved → Paid flow.
              </div>
            ) : (
              <div className="table-wrap">
                <table className="req-table">
                  <thead>
                    <tr>
                      <th>Participant</th>
                      <th>Purpose</th>
                      <th className="num">Amount</th>
                      <th>Status</th>
                      <th>Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {requests.map((r) => {
                      const allowApprove =
                        testRbacMode || (canDecide && r.status === "Pending");
                      const allowReject =
                        testRbacMode || (canDecide && r.status === "Pending");
                      const allowPay =
                        testRbacMode || (canPay && r.status === "Approved");
                      return (
                        <tr key={r.id}>
                          <td>
                            <div className="cell-main">
                              {participantNameById[r.participant_id] || r.participant_id}
                            </div>
                            <code className="cell-sub" title={r.id}>
                              {r.id.slice(0, 8)}…
                            </code>
                          </td>
                          <td>
                            <div className="cell-main">{r.purpose}</div>
                            <div className="cell-sub">{r.created_at}</div>
                          </td>
                          <td className="num">
                            <div className="cell-main">{formatUsd(r.amount_cents)}</div>
                            <div className="cell-sub">{r.amount_cents.toLocaleString()}¢</div>
                          </td>
                          <td>
                            <span className={`status-pill status-${r.status.toLowerCase()}`}>
                              {r.status}
                            </span>
                          </td>
                          <td>
                            <div className="action-btns">
                              <button
                                className="btn btn-xs btn-approve"
                                disabled={busy || !allowApprove}
                                onClick={() => handleRowAction("approve_request", r.id)}
                                title={!canDecide ? "Manager only" : "Approve request"}
                              >
                                Approve
                              </button>
                              <button
                                className="btn btn-xs btn-reject"
                                disabled={busy || !allowReject}
                                onClick={() => handleRowAction("reject_request", r.id)}
                                title={!canDecide ? "Manager only" : "Reject request"}
                              >
                                Reject
                              </button>
                              <button
                                className="btn btn-xs btn-pay"
                                disabled={busy || !allowPay}
                                onClick={() => handleRowAction("record_payment", r.id)}
                                title={!canPay ? "Finance only" : "Record payment"}
                              >
                                Pay
                              </button>
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          <div className="card log-card">
            <div className="card-header">
              <h2>Live MCP Tool Call Log ({callLog.length})</h2>
              <button className="btn btn-sm btn-ghost" onClick={() => setCallLog([])}>
                Clear
              </button>
            </div>
            <div className="log-list">
              {callLog.length === 0 && (
                <div className="empty-state">MCP stdio calls will appear here.</div>
              )}
              {callLog.map((entry) => {
                const ok = entry.response?.ok === true;
                const badge = ok ? "OK" : entry.response?.error?.code || "ERROR";
                const isOpen = expandedLogId === entry.id;
                return (
                  <div key={entry.id} className={`log-item ${ok ? "log-ok" : "log-err"}`}>
                    <button
                      className="log-row"
                      onClick={() => setExpandedLogId(isOpen ? null : entry.id)}
                    >
                      <span className={`log-badge ${ok ? "ok" : "err"}`}>{badge}</span>
                      <code className="log-staff">{entry.staff_id}</code>
                      <code className="log-tool">{entry.tool}</code>
                      <span className="log-meta">
                        {entry.duration_ms}ms · {entry.timestamp}
                      </span>
                    </button>
                    {isOpen && (
                      <div className="log-detail">
                        <div>
                          <strong>Arguments</strong>
                          <pre>{JSON.stringify(entry.arguments, null, 2)}</pre>
                        </div>
                        <div>
                          <strong>MCP structuredContent (isError={String(entry.isError)})</strong>
                          <pre>{JSON.stringify(entry.response, null, 2)}</pre>
                        </div>
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          </div>
        </div>
      </main>

      <footer className="footer">
        <span>DB: <code>{dbPath || ".data/assistance.db"}</code></span>
        <span>Every action launches <code>python -m assistance.server</code> over stdio with the active <code>STAFF_ID</code>.</span>
      </footer>

      {toolsModal && (
        <div className="modal-backdrop" onClick={() => setToolsModal(null)}>
          <div className="modal" onClick={(e) => e.stopPropagation()}>
            <div className="card-header">
              <h2>
                Discovered MCP Tools ({toolsModal.tools.length}) ·{" "}
                <code>{toolsModal.staff_id}</code> ({toolsModal.duration_ms}ms)
              </h2>
              <button className="btn btn-sm btn-ghost" onClick={() => setToolsModal(null)}>
                Close
              </button>
            </div>
            <div className="tools-list">
              {toolsModal.tools.map((t) => (
                <div key={t.name} className="tool-card">
                  <div className="tool-title">
                    <code>{t.name}</code>
                    <span>{t.description}</span>
                  </div>
                  <details>
                    <summary>inputSchema &amp; outputSchema</summary>
                    <pre>{JSON.stringify({ inputSchema: t.inputSchema, outputSchema: t.outputSchema }, null, 2)}</pre>
                  </details>
                </div>
              ))}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
