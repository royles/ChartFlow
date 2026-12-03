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

// Draws a Vega-Lite spec. Vega is loaded on first use so the rest of the app stays small.
export default function ChartView({ spec, label }) {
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
        return embed(host.current, recolor(spec, scheme), {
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
  }, [spec, scheme])

  return (
    <div className="chart-view">
      {error ? <p className="banner">{error}</p> : null}
      <div ref={host} className="chart-host" role="img" aria-label={label || spec?.description || "Chart"} />
    </div>
  )
}
