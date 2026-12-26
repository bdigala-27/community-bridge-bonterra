export async function fetchActors() {
  const res = await fetch("/api/actors");
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || "Failed to load actors");
  return data;
}

export async function callMcpTool(staffId, tool, args = {}) {
  const res = await fetch("/api/mcp/call", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ staff_id: staffId, tool, arguments: args }),
  });
  return res.json();
}

export async function discoverMcpTools(staffId) {
  const res = await fetch(`/api/mcp/tools?staff_id=${encodeURIComponent(staffId)}`);
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || "Failed to discover tools");
  return data;
}

export async function resetFixtures() {
  const res = await fetch("/api/reset", { method: "POST" });
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || "Failed to reset fixtures");
  return data;
}
