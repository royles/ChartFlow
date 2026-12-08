// ChartFlow's MCP App: draws the chart or dashboard a tool returned, interactively, inside the host's sandboxed frame.
// It talks to the host with the MCP Apps postMessage protocol and makes no network requests of its own.
import embed from "vega-embed"
import { expressionInterpreter } from "vega-interpreter"

const PROTOCOL = "2026-01-26"
let nextId = 1
const waiting = new Map()
let theme = "light"
let latest = null
let views = []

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

// Chart heights for dashboard tiles, so the charts in a row line up.
const TILE_HEIGHTS = { small: 110, medium: 240, large: 400 }

function fitHeight(spec, height) {
  if (!height || typeof spec?.height !== "number") return spec
  return { ...spec, height }
}

async function embedChart(host, chart, height) {
  host.setAttribute("aria-label", chart.description || chart.title || "Chart")
  try {
    views.push(await embed(host, recolor(fitHeight(chart.spec, height)), { actions: false, renderer: "svg", config: config(), tooltip: true, ast: true, expr: expressionInterpreter, mode: "vega-lite" }))
  } catch (err) {
    host.textContent = `The chart could not be drawn: ${err.message || err}`
  }
}

function element(tag, props = {}, children = []) {
  const node = Object.assign(document.createElement(tag), props)
  node.append(...children)
  return node
}

function notesList(notes) {
  return element("ul", { className: "notes" }, (notes || []).map((text) => element("li", { textContent: text })))
}

async function drawChart(chart) {
  const host = element("div", { className: "chart" })
  host.setAttribute("role", "img")
  root().replaceChildren(host, notesList(chart.notes))
  await embedChart(host, chart)
}

// Tiles follow the page order, so what is read first is seen first; on a narrow frame they stack in one column.
async function drawDashboard(board) {
  const grid = element("div", { className: "board" })
  const heading = element("h1", { textContent: board.title || "Dashboard" })
  const parts = [heading]
  if (board.description) parts.push(element("p", { className: "lede", textContent: board.description }))
  parts.push(grid)
  root().replaceChildren(...parts)
  const pending = []
  ;(board.tiles || []).forEach((tile, index) => {
    const titleId = `tile-${index}`
    const host = element("div", { className: "chart" })
    host.setAttribute("role", "img")
    const section = element("section", { className: `tile w${tile.width} ${tile.height}` }, [element("h2", { id: titleId, textContent: tile.title })])
    section.setAttribute("aria-labelledby", titleId)
    if (tile.error) section.append(element("p", { className: "warn", textContent: tile.error }))
    if (tile.chart?.spec) {
      section.append(host)
      const about = [element("summary", { textContent: "Text description" }), element("p", { textContent: tile.chart.description || "" }), notesList(tile.chart.notes)]
      section.append(element("details", {}, about))
      const { title, ...untitled } = tile.chart.spec
      pending.push(embedChart(host, { ...tile.chart, spec: untitled }, TILE_HEIGHTS[tile.height]))
    } else {
      const head = element("tr", {}, (tile.columns || []).map((name) => element("th", { textContent: name })))
      const body = (tile.rows || []).map((row) => element("tr", {}, row.map((value) => element("td", { textContent: value === null ? "" : String(value) }))))
      section.append(element("div", { className: "table-wrap" }, [element("table", {}, [element("thead", {}, [head]), element("tbody", {}, body)])]))
    }
    grid.append(section)
  })
  await Promise.all(pending)
}

function root() {
  return document.getElementById("chart")
}

async function draw(content) {
  latest = content
  views.forEach((item) => item.finalize())
  views = []
  if (content?.dashboard) await drawDashboard(content.dashboard)
  else if (content?.chart?.spec) await drawChart(content.chart)
  else root().textContent = "No chart in this result."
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
  if (message.method === "ui/notifications/tool-result") draw(message.params?.structuredContent)
  else if (message.method === "ui/notifications/host-context-changed") applyContext(message.params)
  else if (message.method === "ui/resource-teardown" && message.id !== undefined) {
    views.forEach((item) => item.finalize())
    send({ id: message.id, result: {} })
  } else if (message.method && message.id !== undefined) send({ id: message.id, error: { code: -32601, message: "Not supported" } })
})

new ResizeObserver(reportSize).observe(document.body)

request("ui/initialize", { protocolVersion: PROTOCOL, appInfo: { name: "ChartFlow chart", version: "1.0.0" }, appCapabilities: {} }).then((reply) => {
  applyContext(reply.hostContext)
  send({ method: "ui/notifications/initialized", params: {} })
})
