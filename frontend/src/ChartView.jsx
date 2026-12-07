import { useEffect, useRef, useState } from "react"

const dark = () => window.matchMedia?.("(prefers-color-scheme: dark)").matches

function theme(isDark) {
  const text = isDark ? "#e4e4e7" : "#27272a"
  const grid = isDark ? "#3f3f46" : "#e4e4e7"
  const axis = { labelColor: text, titleColor: text, domainColor: grid, tickColor: grid, gridColor: grid, labelFontSize: 12, titleFontSize: 12 }
  return {
    background: "transparent",
    view: { stroke: "transparent" },
    axis,
    legend: { labelColor: text, titleColor: text, labelFontSize: 12, titleFontSize: 12 },
    title: { color: text, fontSize: 15, anchor: "start" },
    text: { color: text },
    concat: { spacing: 28 },
  }
}

// The server draws for a white page. On a dark page, swap each series colour for its dark-page partner.
function recolor(spec, isDark) {
  const light = spec?.usermeta?.palette
  const night = spec?.usermeta?.darkPalette
  if (!isDark || !light || !night) return spec
  const pairs = new Map(light.map((hex, i) => [hex.toLowerCase(), night[i]]))
  return JSON.parse(JSON.stringify(spec).replace(/#[0-9a-fA-F]{6}\b/g, (hex) => pairs.get(hex.toLowerCase()) || hex))
}

// Vega sizes "container"-wide charts on window resize only. When a chart's box changes without the window changing
// (the details panel opening, say), nudge every chart once per frame.
let nudging = false
const widths = new WeakMap()
const watcher = typeof ResizeObserver === "undefined" ? null : new ResizeObserver((entries) => {
  const changed = entries.some((entry) => {
    const width = Math.round(entry.contentRect.width)
    const before = widths.get(entry.target)
    widths.set(entry.target, width)
    return before !== undefined && before !== width
  })
  if (!changed || nudging) return
  nudging = true
  requestAnimationFrame(() => {
    nudging = false
    window.dispatchEvent(new Event("resize"))
  })
})

// A single-view chart with a fixed height can grow to fill its box. Tall bar lists (a height per bar) and stacked
// small multiples keep their own heights, and scroll if they need to.
export function canFill(spec) {
  return typeof spec?.height === "number" && !spec.vconcat && !spec.hconcat && !spec.concat && !spec.facet
}

function fitted(spec, fill, bare) {
  if (!fill && !bare) return spec
  const out = { ...spec }
  if (fill && canFill(spec)) out.height = "container"
  if (bare) delete out.title
  return out
}

// Draws a Vega-Lite spec. Vega is loaded on first use so the rest of the app stays small.
// fill: grow to the height of the surrounding box. bare: leave the title out, for when the page shows it.
export default function ChartView({ spec, label, fill = false, bare = false }) {
  const host = useRef(null)
  const [error, setError] = useState("")
  const [scheme, setScheme] = useState(dark())

  useEffect(() => {
    const query = window.matchMedia?.("(prefers-color-scheme: dark)")
    if (!query) return undefined
    const onChange = () => setScheme(query.matches)
    query.addEventListener("change", onChange)
    return () => query.removeEventListener("change", onChange)
  }, [])

  useEffect(() => {
    let view = null
    let cancelled = false
    setError("")
    import("vega-embed")
      .then(({ default: embed }) => {
        if (cancelled || !host.current) return null
        return embed(host.current, recolor(fitted(spec, fill, bare), scheme), {
          actions: false,
          renderer: "svg",
          config: theme(scheme),
          tooltip: true,
          ast: true,
          mode: "vega-lite",
        })
      })
      .then((result) => {
        if (!result) return
        if (cancelled) result.finalize()
        else view = result
      })
      .catch((err) => !cancelled && setError(err.message || "The chart could not be drawn."))
    return () => {
      cancelled = true
      view?.finalize()
    }
  }, [spec, scheme, fill, bare])

  useEffect(() => {
    const node = host.current
    if (!watcher || !node) return undefined
    watcher.observe(node)
    return () => watcher.unobserve(node)
  }, [])

  return (
    <div className={`chart-view${fill && canFill(spec) ? " fill" : ""}`}>
      {error ? <p className="banner">{error}</p> : null}
      <div ref={host} className="chart-host" role="img" aria-label={label || spec?.description || "Chart"} />
    </div>
  )
}
