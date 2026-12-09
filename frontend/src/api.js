let csrf = ""
export const setCsrf = (value) => {
  csrf = value || ""
}

async function request(path, options = {}) {
  const headers = { "Content-Type": "application/json", ...(options.headers || {}) }
  if (csrf && options.method && options.method !== "GET") headers["X-CSRF-Token"] = csrf
  const response = await fetch(path, { ...options, headers, credentials: "same-origin" })
  if (response.status === 401 && !path.startsWith("/api/auth/")) window.dispatchEvent(new Event("chartflow:signed-out"))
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
  peers: () => request("/api/peers"),
  kinds: () => request("/api/kinds"),
  listSources: () => request("/api/data-sources"),
  getSource: (id) => request(ds(id)),
  createSource: (payload) => request("/api/data-sources", json("POST", payload)),
  updateSource: (id, payload) => request(ds(id), json("PATCH", payload)),
  deleteSource: (id) => request(ds(id), { method: "DELETE" }),
  testConnection: (payload) => request("/api/data-sources/test", json("POST", payload)),
  schema: (id) => request(`/api/data-sources/${id}/schema`),
  inferSchema: (id) => request(`/api/data-sources/${id}/schema/infer`, json("POST", {})),
  setSchemaLink: (id, link, status) => request(`/api/data-sources/${id}/schema/links`, json("PATCH", { id: link, status })),
  setTableLayer: (id, table, layer) => request(`/api/data-sources/${id}/schema/tables/${table}`, json("PATCH", { layer })),
  adviseSignIn: (payload) => request("/api/data-sources/advise", json("POST", payload)),
  parseJdbc: (url) => request("/api/data-sources/parse-url", json("POST", { url })),
  connectionChoices: (payload) => request("/api/data-sources/choices", json("POST", payload)),
  refreshCatalog: (id, jobId) => request(`${ds(id)}/refresh`, { method: "POST", headers: { "X-Upload-Id": jobId } }),
  progress: (jobId) => request(`/api/progress/${jobId}`),
  starterQuestions: (id) => request(`${ds(id)}/starter-questions`),
  remakeStarterQuestions: (id) => request(`${ds(id)}/starter-questions`, { method: "POST" }),
  listTables: (id) => request(`${ds(id)}/tables`),
  updateTable: (id, tableId, payload) => request(`${ds(id)}/tables/${tableId}`, json("PATCH", payload)),
  setAllTables: (id, included) => request(`${ds(id)}/tables/all`, json("POST", { included })),
  preview: (id, tableId, rows = 25) => request(`${ds(id)}/tables/${tableId}/preview?rows=${rows}`),
  columnValues: (id, tableId, column) => request(`${ds(id)}/tables/${tableId}/columns/${encodeURIComponent(column)}`),
  find: (id, question) => request(`${ds(id)}/find`, json("POST", { question })),
  builder: (id, payload) => request(`${ds(id)}/builder`, json("POST", payload)),
  chart: (id, payload) => request(`${ds(id)}/chart`, json("POST", { source: "ui", ...payload })),
  ask: (id, payload, signal) => request(`${ds(id)}/ask`, { ...json("POST", { source: "ui", ...payload }), signal }),
  questionProgress: (requestId) => request(`/api/questions/${encodeURIComponent(requestId)}/progress`),
  stopQuestion: (requestId) => request(`/api/questions/${encodeURIComponent(requestId)}/stop`, json("POST", {})),
  uploadFile: (name, content, conversationId) => request("/api/uploads", json("POST", { name, content, conversation_id: conversationId || undefined })),
  deleteUpload: (id) => request(`/api/uploads/${id}`, { method: "DELETE" }),
  listChats: (id) => request(`${ds(id)}/conversations`),
  getChat: (id) => request(`/api/conversations/${id}`),
  deleteChat: (id) => request(`/api/conversations/${id}`, { method: "DELETE" }),
  getInteraction: (id) => request(`/api/interactions/${id}`),
  rate: (id, payload) => request(`/api/interactions/${id}/feedback`, json("POST", payload)),
  review: (id) => request(`/api/interactions/${id}/review`, { method: "POST" }),
  rechart: (id, type, options = {}) => {
    const params = new URLSearchParams({ type })
    for (const [key, value] of Object.entries(options)) if (value !== undefined && value !== null) params.set(key, String(value))
    return request(`/api/interactions/${id}/chart?${params}`)
  },
  listDashboards: () => request("/api/dashboards"),
  createDashboard: (title, description = "") => request("/api/dashboards", json("POST", { title, description })),
  getDashboard: (id) => request(`/api/dashboards/${id}`),
  updateDashboard: (id, payload) => request(`/api/dashboards/${id}`, json("PATCH", payload)),
  deleteDashboard: (id) => request(`/api/dashboards/${id}`, { method: "DELETE" }),
  refreshDashboard: (id) => request(`/api/dashboards/${id}/refresh`, { method: "POST" }),
  arrangeDashboard: (id) => request(`/api/dashboards/${id}/arrange`, { method: "POST" }),
  addTile: (id, payload) => request(`/api/dashboards/${id}/tiles`, json("POST", payload)),
  updateTile: (id, tileId, payload) => request(`/api/dashboards/${id}/tiles/${tileId}`, json("PATCH", payload)),
  removeTile: (id, tileId) => request(`/api/dashboards/${id}/tiles/${tileId}`, { method: "DELETE" }),
  audit: (params) => request(`/api/audit?${new URLSearchParams(params)}`),
  getModels: () => request("/api/models"),
  saveModels: (payload) => request("/api/models", json("PUT", payload)),
  testModel: (role, settings) => request("/api/models/test", json("POST", { role, settings })),
  advanced: () => request("/api/advanced"),
  saveAdvanced: (payload) => request("/api/advanced", json("PUT", payload)),
  agent: () => request("/api/agent"),
  callTool: (tool, args) => request("/api/agent/call", json("POST", { tool, arguments: args })),
  session: () => request("/api/auth/session"),
  login: (username, password) => request("/api/auth/login", json("POST", { username, password })),
  logout: () => request("/api/auth/logout", { method: "POST" }),
  changePassword: (current, next) => request("/api/auth/password", json("POST", { current, new: next })),
  users: () => request("/api/auth/users"),
  createUser: (payload) => request("/api/auth/users", json("POST", payload)),
  updateUser: (name, payload) => request(`/api/auth/users/${encodeURIComponent(name)}`, json("PATCH", payload)),
  deleteUser: (name) => request(`/api/auth/users/${encodeURIComponent(name)}`, { method: "DELETE" }),
  tokens: (all = false) => request(`/api/auth/tokens${all ? "?all=true" : ""}`),
  createToken: (payload) => request("/api/auth/tokens", json("POST", payload)),
  revokeToken: (id) => request(`/api/auth/tokens/${id}`, { method: "DELETE" }),
}
