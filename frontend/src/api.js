async function request(path, options = {}) {
  const init = { ...options, headers: { "Content-Type": "application/json", ...(options.headers || {}) } }
  const response = await fetch(path, init)
  if (response.status === 204) return null
  const text = await response.text()
  let body = null
  try {
    body = text ? JSON.parse(text) : null
  } catch {
    // not JSON
  }
  if (!response.ok) throw new Error(errorMessage(body, response.statusText || `Request failed (${response.status})`))
  return body
}

function errorMessage(body, fallback) {
  if (!body) return fallback
  if (typeof body.detail === "string") return body.detail
  if (Array.isArray(body.detail)) return body.detail.map((item) => item.msg || String(item)).join(" ")
  return fallback
}

const json = (method, payload) => ({ method, body: JSON.stringify(payload ?? {}) })
const ds = (id) => `/api/data-sources/${encodeURIComponent(id)}`

export const api = {
  kinds: () => request("/api/kinds"),
  listSources: () => request("/api/data-sources"),
  getSource: (id) => request(ds(id)),
  createSource: (payload) => request("/api/data-sources", json("POST", payload)),
  updateSource: (id, payload) => request(ds(id), json("PATCH", payload)),
  deleteSource: (id) => request(ds(id), { method: "DELETE" }),
  testConnection: (payload) => request("/api/data-sources/test", json("POST", payload)),
  refreshCatalog: (id, jobId) => request(`${ds(id)}/refresh`, { method: "POST", headers: { "X-Upload-Id": jobId } }),
  progress: (jobId) => request(`/api/progress/${jobId}`),
  listTables: (id) => request(`${ds(id)}/tables`),
  updateTable: (id, tableId, payload) => request(`${ds(id)}/tables/${tableId}`, json("PATCH", payload)),
  setAllTables: (id, included) => request(`${ds(id)}/tables/all`, json("POST", { included })),
  preview: (id, tableId, rows = 25) => request(`${ds(id)}/tables/${tableId}/preview?rows=${rows}`),
  columnValues: (id, tableId, column) => request(`${ds(id)}/tables/${tableId}/columns/${encodeURIComponent(column)}`),
  find: (id, question) => request(`${ds(id)}/find`, json("POST", { question })),
  builder: (id, payload) => request(`${ds(id)}/builder`, json("POST", payload)),
  chart: (id, payload) => request(`${ds(id)}/chart`, json("POST", { source: "ui", ...payload })),
  ask: (id, payload) => request(`${ds(id)}/ask`, json("POST", { source: "ui", ...payload })),
  listChats: (id) => request(`${ds(id)}/conversations`),
  getChat: (id) => request(`/api/conversations/${id}`),
  deleteChat: (id) => request(`/api/conversations/${id}`, { method: "DELETE" }),
  getInteraction: (id) => request(`/api/interactions/${id}`),
  rate: (id, payload) => request(`/api/interactions/${id}/feedback`, json("POST", payload)),
  review: (id) => request(`/api/interactions/${id}/review`, { method: "POST" }),
  rechart: (id, type) => request(`/api/interactions/${id}/chart?type=${encodeURIComponent(type)}`),
  audit: (params) => request(`/api/audit?${new URLSearchParams(params)}`),
  getModels: () => request("/api/models"),
  saveModels: (payload) => request("/api/models", json("PUT", payload)),
  testModel: (role, settings) => request("/api/models/test", json("POST", { role, settings })),
  advanced: () => request("/api/advanced"),
  saveAdvanced: (payload) => request("/api/advanced", json("PUT", payload)),
  agent: () => request("/api/agent"),
  callTool: (tool, args) => request("/api/agent/call", json("POST", { tool, arguments: args })),
}
