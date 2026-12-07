import { useState } from "react"
import { api } from "./api"
import ChartView from "./ChartView"
import { Icon } from "./components"

export const TYPE_LABELS = {
  kpi: "Single value",
  bar: "Bar",
  grouped_bar: "Grouped bar",
  stacked_bar: "Stacked bar",
  line: "Line",
  area: "Area",
  scatter: "Scatter",
  donut: "Donut",
  heatmap: "Heatmap",
  histogram: "Histogram",
  table: "Table",
}

export function percent(value) {
  return value === null || value === undefined ? "–" : `${Math.round(value * 100)}%`
}

export function formatCell(value) {
  if (value === null || value === undefined) return ""
  if (typeof value === "number") return Number.isInteger(value) ? String(value) : String(Math.round(value * 1000) / 1000)
  return String(value)
}

export function DataTable({ columns, rows, limit = 100 }) {
  const shown = rows.slice(0, limit)
  return (
    <div className="grid-wrap">
      <table className="grid">
        <thead>
          <tr>
            {columns.map((column) => (
              <th key={column.name} title={column.dtype || column.type || ""}>
                {column.name}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {shown.map((row, index) => (
            <tr key={index}>
              {row.map((value, cell) => (
                <td key={cell} className={typeof value === "number" ? "num" : ""}>
                  {formatCell(value)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      {rows.length > limit ? <p className="muted tiny">Showing {limit} of {rows.length} rows.</p> : null}
      {rows.length === 0 ? <p className="muted tiny">No rows.</p> : null}
    </div>
  )
}

export function CardTitle({ chart }) {
  return chart.type === "table" || !chart.spec ? <h2>{chart.title}</h2> : null
}

export function TypeChips({ chart, onPick, busy }) {
  const types = [chart.type, ...(chart.alternatives || []).filter((item) => item !== chart.type)]
  if (types.length < 2) return null
  return (
    <div className="chips" role="group" aria-label="Chart type">
      {types.map((type) => (
        <button
          key={type}
          type="button"
          className={`chip ${type === chart.type ? "on" : ""}`}
          aria-pressed={type === chart.type}
          disabled={busy}
          onClick={() => type !== chart.type && onPick(type)}
        >
          {TYPE_LABELS[type] || type}
        </button>
      ))}
    </div>
  )
}

const SORTS = {
  category: [["auto", "Default order"], ["value_desc", "Largest first"], ["value_asc", "Smallest first"], ["asc", "A to Z"], ["desc", "Z to A"]],
  time: [["auto", "Default order"], ["asc", "Oldest first"], ["desc", "Newest first"], ["value_desc", "Largest first"], ["value_asc", "Smallest first"]],
  value: [["auto", "Low to high"], ["desc", "High to low"]],
}
const ERROR_BARS = [["off", "Off"], ["auto", "On"], ["ci", "95% confidence interval"], ["stderr", "Standard error"], ["stdev", "Standard deviation"]]
const FORECAST = [["0", "Off"], ["auto", "Auto"], ["3", "3 periods"], ["6", "6 periods"], ["12", "12 periods"], ["24", "24 periods"]]

// Sort each axis, add error bars or a forecast. Only the options that fit this chart are offered.
export function ChartOptions({ chart, onChange, busy }) {
  if (chart.type === "table" || !chart.spec) return null
  const options = chart.options || {}
  const axes = chart.axes || {}
  const forecast = String(options.forecast ?? "0")
  const choose = (key) => (event) => onChange({ [key]: event.target.value })
  const forecastChoices = FORECAST.some(([value]) => value === forecast) ? FORECAST : [...FORECAST, [forecast, `${forecast} periods`]]
  return (
    <div className="chart-options" role="group" aria-label="Chart options">
      {["x", "y"].map((axis) =>
        axes[axis] ? (
          <label key={axis}>
            <span>{axes[axis].title}</span>
            <select value={options[`sort_${axis}`] || "auto"} onChange={choose(`sort_${axis}`)} disabled={busy}>
              {SORTS[axes[axis].kind].map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </select>
          </label>
        ) : null,
      )}
      {chart.can?.error_bars ? (
        <label>
          <span>Error bars</span>
          <select value={options.error_bars || "off"} onChange={choose("error_bars")} disabled={busy}>
            {ERROR_BARS.map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
        </label>
      ) : null}
      {chart.can?.forecast || forecast !== "0" ? (
        <label>
          <span>Forecast</span>
          <select value={forecast} onChange={choose("forecast")} disabled={busy}>
            {forecastChoices.map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
        </label>
      ) : null}
    </div>
  )
}

export function ChartBody({ chart, columns, rows }) {
  if (chart.type === "table" || !chart.spec) {
    return <DataTable columns={columns} rows={rows} limit={50} />
  }
  return (
    <>
      <ChartView spec={chart.spec} label={chart.description} fill={chart.type !== "kpi"} />
      {chart.notes?.length ? (
        <ul className="notes">
          {chart.notes.map((note) => (
            <li key={note}>{note}</li>
          ))}
        </ul>
      ) : null}
      <details className="alt-text">
        <summary>Text description and data</summary>
        <p>{chart.description}</p>
        <DataTable columns={columns} rows={rows} limit={25} />
      </details>
    </>
  )
}

const REASONS = [
  ["wrong_data", "Wrong data"],
  ["wrong_sql", "Wrong query"],
  ["wrong_chart", "Wrong chart"],
  ["hard_to_read", "Hard to read"],
  ["incomplete", "Incomplete"],
  ["other", "Other"],
]

export function Feedback({ interactionId, initial }) {
  const [rating, setRating] = useState(initial?.rating || null)
  const [reason, setReason] = useState(initial?.reason || "")
  const [comment, setComment] = useState(initial?.comment || "")
  const [saved, setSaved] = useState("")
  const [error, setError] = useState("")

  async function send(next, why = "", note = "") {
    setError("")
    try {
      const result = await api.rate(interactionId, { rating: next || "none", reason: why, comment: note })
      setRating(result.rating)
      setSaved("Thanks, saved.")
    } catch (err) {
      setError(err.message)
    }
  }

  function toggle(value) {
    const next = rating === value ? null : value
    setRating(next)
    setSaved("")
    if (next !== "down") send(next)
  }

  return (
    <div className="feedback">
      <div className="thumbs">
        <button type="button" className={`thumb up ${rating === "up" ? "on" : ""}`} aria-pressed={rating === "up"} aria-label="Good chart" onClick={() => toggle("up")}>
          <Icon name="thumbUp" />
        </button>
        <button type="button" className={`thumb down ${rating === "down" ? "on" : ""}`} aria-pressed={rating === "down"} aria-label="Bad chart" onClick={() => toggle("down")}>
          <Icon name="thumbDown" />
        </button>
        {saved ? <span className="saved" role="status">{saved}</span> : null}
      </div>
      {rating === "down" ? (
        <div className="why">
          <div className="chips" role="group" aria-label="What went wrong">
            {REASONS.map(([key, label]) => (
              <button key={key} type="button" className={`chip ${reason === key ? "on" : ""}`} aria-pressed={reason === key} onClick={() => setReason(key)}>
                {label}
              </button>
            ))}
          </div>
          <div className="comment">
            <input value={comment} maxLength={1000} placeholder="Anything to add? (optional)" onChange={(event) => setComment(event.target.value)} />
            <button type="button" className="secondary small" disabled={!reason} onClick={() => send("down", reason, comment)}>
              Send
            </button>
          </div>
        </div>
      ) : null}
      {error ? <p className="banner">{error}</p> : null}
    </div>
  )
}

export function scoreTone(score) {
  if (score === null || score === undefined) return ""
  return score >= 4 ? "good" : score === 3 ? "fair" : "poor"
}

export function ReviewBadges({ review, onOpen }) {
  if (!review) return null
  const checks = review.checks || []
  const failed = checks.filter((item) => item.status === "fail").length
  const warned = checks.filter((item) => item.status === "warn").length
  const llm = review.llm
  return (
    <div className="badges">
      {checks.length ? (
        <button type="button" className={`score ${failed ? "poor" : warned ? "fair" : "good"}`} onClick={onOpen} title="Automatic accessibility checks">
          Accessibility {checks.length - failed - warned}/{checks.length}
        </button>
      ) : null}
      {llm ? (
        <>
          <button type="button" className={`score ${scoreTone(llm.sql?.score)}`} onClick={onOpen} title="Judge: does the query answer the question?">
            SQL {llm.sql?.score ?? "–"}/5
          </button>
          <button type="button" className={`score ${scoreTone(llm.chart?.score)}`} onClick={onOpen} title="Judge: is the chart suitable and meaningful?">
            Chart {llm.chart?.score ?? "–"}/5
          </button>
        </>
      ) : null}
      {review.status === "pending" ? <span className="muted tiny scoring">Judge is reviewing…</span> : null}
      {review.status === "error" ? <span className="muted tiny" title={review.error}>Judge could not review</span> : null}
    </div>
  )
}

export function ReviewDetails({ review, interactionId, onReview, reviewing }) {
  if (!review) return <p className="muted">No review for this answer.</p>
  const llm = review.llm
  const canJudge = review.status !== "pending"
  return (
    <div className="review">
      <section>
        <h3>Accessibility</h3>
        <ul className="checks">
          {(review.checks || []).map((item) => (
            <li key={item.id} className={item.status}>
              <b aria-hidden="true">{item.status === "pass" ? "✓" : item.status === "warn" ? "!" : "✕"}</b>
              <span>
                <strong>{item.label}</strong>
                <small>{item.status === "pass" ? "" : `${item.status}: `}{item.detail}</small>
              </span>
            </li>
          ))}
        </ul>
      </section>
      <section>
        <h3>Judge</h3>
        {llm ? (
          <>
            <p>{llm.summary}</p>
            <JudgePart title="SQL" part={llm.sql} />
            <JudgePart title="Chart" part={llm.chart} />
            <div className="judge-part">
              <strong>Written answer</strong> {llm.narrative?.supported ? <span className="score good">Supported by the data</span> : <span className="score poor">Not fully supported</span>}
              {(llm.narrative?.issues || []).map((issue) => (
                <p key={issue} className="issue">{issue}</p>
              ))}
            </div>
            {llm.sql?.suggested_sql ? (
              <>
                <p className="label">Suggested SQL</p>
                <pre className="snippet-code">{llm.sql.suggested_sql}</pre>
              </>
            ) : null}
            <p className="muted tiny">Reviewed by {review.model ? `${review.model.model || review.model.provider}` : "the judge model"}.</p>
          </>
        ) : (
          <p className="muted">
            {review.status === "pending"
              ? "The judge is reviewing this answer."
              : review.status === "error"
                ? `The judge could not review it: ${review.error}`
                : "Not reviewed by a judge model."}
          </p>
        )}
        {interactionId && canJudge ? (
          <button type="button" className="secondary small" disabled={reviewing} onClick={onReview}>
            {reviewing ? "Reviewing…" : llm ? "Review again" : "Ask the judge"}
          </button>
        ) : null}
      </section>
    </div>
  )
}

function JudgePart({ title, part }) {
  if (!part) return null
  return (
    <div className="judge-part">
      <strong>{title}</strong> <span className={`score ${scoreTone(part.score)}`}>{part.score ?? "–"}/5</span>
      {(part.issues || []).map((issue) => (
        <p key={issue} className="issue">{issue}</p>
      ))}
    </div>
  )
}
