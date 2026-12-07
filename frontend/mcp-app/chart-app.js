// ChartFlow's MCP App: draws the chart a tool returned, interactively, inside the host's sandboxed frame.
// It talks to the host with the MCP Apps postMessage protocol and makes no network requests of its own.
import embed from "vega-embed"
import { expressionInterpreter } from "vega-interpreter"

const PROTOCOL = "2026-01-26"
let nextId = 1
const waiting = new Map()
let theme = "light"
let latest = null
let view = null

function send(message) {
  window.parent.postMessage({ jsonrpc: "2.0", ...message }, "*")
}

function request(method, params) {
  const id = nextId++
  send({ id, method, params })
  return new Promise((resolve) => waiting.set(id, resolve))
}

function recolor(spec) {
  const light = spec?.usermeta?.palette
  const night = spec?.usermeta?.darkPalette
  if (theme !== "dark" || !light || !night) return spec
  const pairs = new Map(light.map((hex, i) => [hex.toLowerCase(), night[i]]))
  return JSON.parse(JSON.stringify(spec).replace(/#[0-9a-fA-F]{6}\b/g, (hex) => pairs.get(hex.toLowerCase()) || hex))
}

function config() {
  const text = theme === "dark" ? "#e4e4e7" : "#27272a"
  const grid = theme === "dark" ? "#3f3f46" : "#e4e4e7"
  const axis = { labelColor: text, titleColor: text, domainColor: grid, tickColor: grid, gridColor: grid }
  return { background: "transparent", view: { stroke: "transparent" }, axis, legend: { labelColor: text, titleColor: text }, title: { color: text }, text: { color: text } }
}

function applyContext(context) {
  if (context?.theme === "dark" || context?.theme === "light") theme = context.theme
  document.documentElement.dataset.theme = theme
  if (latest) draw(latest)
}

function reportSize() {
  send({ method: "ui/notifications/size-changed", params: { width: document.documentElement.scrollWidth, height: document.documentElement.scrollHeight } })
}

async function draw(chart) {
  latest = chart
  const host = document.getElementById("chart")
  const notes = document.getElementById("notes")
  view?.finalize()
  view = null
  if (!chart?.spec) {
    host.textContent = "No chart in this result."
    reportSize()
    return
  }
  host.setAttribute("aria-label", chart.description || chart.title || "Chart")
  try {
    const result = await embed(host, recolor(chart.spec), { actions: false, renderer: "svg", config: config(), tooltip: true, ast: true, expr: expressionInterpreter, mode: "vega-lite" })
    view = result
  } catch (err) {
    host.textContent = `The chart could not be drawn: ${err.message || err}`
  }
  notes.replaceChildren(...(chart.notes || []).map((text) => Object.assign(document.createElement("li"), { textContent: text })))
  reportSize()
}

window.addEventListener("message", (event) => {
  if (event.source !== window.parent) return
  const message = event.data
  if (!message || message.jsonrpc !== "2.0") return
  if (message.id !== undefined && !message.method && waiting.has(message.id)) {
    waiting.get(message.id)(message.result || {})
    waiting.delete(message.id)
    return
  }
  if (message.method === "ui/notifications/tool-result") draw(message.params?.structuredContent?.chart)
  else if (message.method === "ui/notifications/host-context-changed") applyContext(message.params)
  else if (message.method === "ui/resource-teardown" && message.id !== undefined) {
    view?.finalize()
    send({ id: message.id, result: {} })
  } else if (message.method && message.id !== undefined) send({ id: message.id, error: { code: -32601, message: "Not supported" } })
})

new ResizeObserver(reportSize).observe(document.body)

request("ui/initialize", { protocolVersion: PROTOCOL, appInfo: { name: "ChartFlow chart", version: "1.0.0" }, appCapabilities: {} }).then((reply) => {
  applyContext(reply.hostContext)
  send({ method: "ui/notifications/initialized", params: {} })
})
