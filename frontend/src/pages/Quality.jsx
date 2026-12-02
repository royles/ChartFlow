import { useCallback, useEffect, useState } from "react"
import { api } from "../api"
import { ChartBody, Feedback, ReviewDetails, TYPE_LABELS, percent } from "../chart-card"

const PAGE = 25
const score = (value) => (value === null || value === undefined ? "–" : `${value}/5`)

export default function Quality({ sources }) {
  const [filters, setFilters] = useState({ source_id: "", rating: "", reviewed: "" })
  const [items, setItems] = useState([])
  const [total, setTotal] = useState(0)
  const [stats, setStats] = useState(null)
  const [error, setError] = useState("")
  const [loading, setLoading] = useState(true)

  const load = useCallback(
    async (offset = 0) => {
      setLoading(true)
      setError("")
      try {
        const page = await api.audit({ ...filters, limit: PAGE, offset })
        setItems((current) => (offset ? [...current, ...page.items] : page.items))
        setTotal(page.total)
        setStats(page.stats)
      } catch (err) {
        setError(err.message)
      } finally {
        setLoading(false)
      }
    },
    [filters],
  )

  useEffect(() => {
    load()
  }, [load])

  const exportUrl = (format) => `/api/audit/export?${new URLSearchParams({ format, source_id: filters.source_id })}`

  return (
    <div className="workspace quality">
      <div className="section-head">
        <h1>Quality</h1>
        <p>
          Every question and chart is kept with its SQL, the models used, and the ratings and judge scores it received. Use it
          to find weak charts and to build test questions.
        </p>
      </div>
      {error ? <p className="banner">{error}</p> : null}

      {stats ? (
        <div className="stats">
          <Stat label="Answers" value={stats.answers} />
          <Stat label="Approval" value={percent(stats.approval)} note={`${stats.up} up · ${stats.down} down`} />
          <Stat label="Judge: SQL" value={score(stats.avg_sql_score)} note="average" />
          <Stat label="Judge: chart" value={score(stats.avg_chart_score)} note="average" />
        </div>
      ) : null}

      <div className="toolbar">
        <select aria-label="Data source" value={filters.source_id} onChange={(event) => setFilters({ ...filters, source_id: event.target.value })}>
          <option value="">All data sources</option>
          {sources.map((item) => (
            <option key={item.id} value={item.id}>
              {item.name}
            </option>
          ))}
        </select>
        <select aria-label="Rating" value={filters.rating} onChange={(event) => setFilters({ ...filters, rating: event.target.value })}>
          <option value="">Any rating</option>
          <option value="down">Thumbs down</option>
          <option value="up">Thumbs up</option>
          <option value="unrated">Not rated</option>
        </select>
        <select aria-label="Judge scores" value={filters.reviewed} onChange={(event) => setFilters({ ...filters, reviewed: event.target.value })}>
          <option value="">Any judge score</option>
          <option value="low">Judge scored 2 or less</option>
        </select>
        <span className="spacer" />
        <a className="button ghost" href={exportUrl("jsonl")} download>
          Export JSONL
        </a>
        <a className="button ghost" href={exportUrl("csv")} download>
          Export CSV
        </a>
      </div>

      {!loading && items.length === 0 ? <p className="muted empty-note">Nothing matches. Ask for a chart and it appears here.</p> : null}

      <div className="audit-list">
        {items.map((item) => (
          <Row key={item.id} item={item} />
        ))}
      </div>
      {items.length < total ? (
        <button type="button" className="secondary" onClick={() => load(items.length)} disabled={loading}>
          {loading ? "Loading…" : `Show more (${total - items.length} left)`}
        </button>
      ) : null}
    </div>
  )
}

function Stat({ label, value, note }) {
  return (
    <div className="stat">
      <span>{label}</span>
      <strong>{value}</strong>
      {note ? <small>{note}</small> : null}
    </div>
  )
}

function Row({ item }) {
  const [open, setOpen] = useState(false)
  const [detail, setDetail] = useState(null)
  const [error, setError] = useState("")
  const [reviewing, setReviewing] = useState(false)
  const llm = item.review?.llm

  async function toggle() {
    setOpen(!open)
    if (open || detail) return
    try {
      setDetail(await api.getInteraction(item.id))
    } catch (err) {
      setError(err.message)
    }
  }

  async function judge() {
    setReviewing(true)
    try {
      const review = await api.review(item.id)
      setDetail((current) => ({ ...current, review }))
    } catch (err) {
      setError(err.message)
    } finally {
      setReviewing(false)
    }
  }

  const rating = item.feedback.rating
  return (
    <article className={`audit-row ${open ? "open" : ""}`}>
      <button type="button" className="audit-head" onClick={toggle} aria-expanded={open}>
        <span className={`rating ${rating || ""}`} aria-label={rating ? `Rated ${rating}` : "Not rated"}>
          {rating === "up" ? "▲" : rating === "down" ? "▼" : "·"}
        </span>
        <span className="q">{item.question}</span>
        <span className="meta-line">
          {item.source_name} · {item.source} · {new Date(item.created_at).toLocaleString()}
        </span>
        <span className="mini">
          {item.mode === "error" ? "failed" : `${TYPE_LABELS[item.chart_type] || item.chart_type || item.mode}${llm ? ` · SQL ${score(llm.sql?.score)} · chart ${score(llm.chart?.score)}` : ""}`}
        </span>
      </button>
      {open ? (
        <div className="audit-body">
          {error ? <p className="banner">{error}</p> : null}
          {item.error ? <p className="why-note">{item.error}</p> : null}
          {item.feedback.reason ? (
            <p className="why-note">
              Marked {item.feedback.reason.replace("_", " ")}
              {item.feedback.comment ? `: ${item.feedback.comment}` : ""}
            </p>
          ) : null}
          {item.narrative ? <p className="answer-text">{item.narrative}</p> : null}
          {item.sql ? (
            <>
              <p className="label">SQL ({item.dialect})</p>
              <pre className="snippet-code sql">{item.sql}</pre>
            </>
          ) : null}
          {detail?.chart?.type ? <ChartBody chart={detail.chart} columns={detail.columns} rows={detail.rows} /> : null}
          {detail ? <ReviewDetails review={detail.review} interactionId={item.id} onReview={judge} reviewing={reviewing} /> : null}
          {item.mode !== "error" ? (
            <div className="audit-actions">
              <Feedback interactionId={item.id} initial={item.feedback} />
            </div>
          ) : null}
        </div>
      ) : null}
    </article>
  )
}
