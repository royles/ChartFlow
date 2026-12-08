import { useCallback, useEffect, useRef, useState } from "react"
import { api } from "../api"
import { DataTable, TYPE_LABELS } from "../chart-card"
import ChartView from "../ChartView"
import { Icon } from "../components"

const WIDTHS = [
  [3, "Quarter"],
  [4, "Third"],
  [6, "Half"],
  [8, "Two thirds"],
  [12, "Full width"],
]
const HEIGHTS = [
  ["small", "Short"],
  ["medium", "Medium"],
  ["large", "Tall"],
]

function when(stamp) {
  if (!stamp) return ""
  const date = new Date(stamp)
  return Number.isNaN(date.getTime()) ? "" : date.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })
}

export function DashboardList() {
  const [boards, setBoards] = useState(null)
  const [title, setTitle] = useState("")
  const [error, setError] = useState("")
  const [find, setFind] = useState("")

  const load = useCallback(() => {
    api
      .listDashboards()
      .then((reply) => setBoards(reply.dashboards))
      .catch((err) => setError(err.message))
  }, [])

  useEffect(load, [load])

  async function create(event) {
    event.preventDefault()
    setError("")
    try {
      const board = await api.createDashboard(title)
      window.location.hash = `#/dashboards/${board.id}`
    } catch (err) {
      setError(err.message)
    }
  }

  const words = find.toLowerCase().split(/\s+/).filter(Boolean)
  const shown = (boards || []).filter((board) => words.every((word) => `${board.title} ${board.description}`.toLowerCase().includes(word)))

  return (
    <div className="workspace">
      <div className="section-head">
        <h1>Dashboards</h1>
        <p>Put charts from separate questions side by side. Under any chart in a chat, choose Add to dashboard.</p>
      </div>
      {error ? <p className="banner" role="alert">{error}</p> : null}
      <form className="new-board" onSubmit={create}>
        <label htmlFor="new-board-title">New dashboard</label>
        <input id="new-board-title" value={title} maxLength={120} placeholder="For example: Weekly sales" onChange={(event) => setTitle(event.target.value)} />
        <button type="submit" disabled={!title.trim()}>
          <Icon name="plus" size={14} /> Create
        </button>
      </form>
      {boards && boards.length > 4 ? (
        <div className="find-board">
          <label htmlFor="find-board">Find a dashboard</label>
          <input id="find-board" type="search" value={find} placeholder="Search titles and descriptions" onChange={(event) => setFind(event.target.value)} />
        </div>
      ) : null}
      {boards === null ? null : boards.length === 0 ? (
        <p className="muted">No dashboards yet.</p>
      ) : shown.length === 0 ? (
        <p className="muted">No dashboards match “{find}”.</p>
      ) : (
        <ul className="board-list">
          {shown.map((board) => (
            <li key={board.id}>
              <a href={`#/dashboards/${board.id}`}>
                <Icon name="layout" size={16} />
                <span>
                  <strong>{board.title}</strong>
                  {board.description ? <span className="board-blurb">{board.description}</span> : null}
                  <small>
                    {board.tiles} {board.tiles === 1 ? "chart" : "charts"} · updated {when(board.updated_at)}
                  </small>
                </span>
              </a>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

export function Dashboard({ id }) {
  const [board, setBoard] = useState(null)
  const [error, setError] = useState("")
  const [editing, setEditing] = useState(false)
  const [busy, setBusy] = useState("")
  const [said, setSaid] = useState("")
  const [dragged, setDragged] = useState(null)
  const [details, setDetails] = useState(false)
  const [undo, setUndo] = useState(null)
  const undoTimer = useRef(null)
  const focusAfter = useRef(null)

  useEffect(() => {
    api
      .getDashboard(id)
      .then(setBoard)
      .catch((err) => setError(err.message))
  }, [id])

  useEffect(() => {
    if (!focusAfter.current || busy) return
    document.getElementById(focusAfter.current)?.focus()
    focusAfter.current = null
  })

  async function run(label, work, announce) {
    setBusy(label)
    setError("")
    try {
      const next = await work()
      if (next) setBoard(next)
      if (announce) setSaid(typeof announce === "function" ? announce(next) : announce)
      return true
    } catch (err) {
      setError(err.message)
      return false
    } finally {
      setBusy("")
    }
  }

  if (error && !board) return <p className="banner" role="alert">{error}</p>
  if (!board) return null
  const tiles = board.tiles

  function move(index, by, focusId) {
    const order = tiles.map((tile) => tile.id)
    const target = index + by
    if (target < 0 || target >= order.length) return
    ;[order[index], order[target]] = [order[target], order[index]]
    focusAfter.current = focusId
    run("move", () => api.updateDashboard(board.id, { order }), `${tiles[index].title} moved to position ${target + 1} of ${order.length}.`)
  }

  function drop(targetIndex) {
    if (dragged === null || dragged === targetIndex) return setDragged(null)
    const order = tiles.map((tile) => tile.id)
    const [moved] = order.splice(dragged, 1)
    order.splice(targetIndex, 0, moved)
    const name = tiles[dragged].title
    setDragged(null)
    run("move", () => api.updateDashboard(board.id, { order }), `${name} moved to position ${targetIndex + 1} of ${order.length}.`)
  }

  function change(tile, payload) {
    run("tile", async () => {
      await api.updateTile(board.id, tile.id, payload)
      return api.getDashboard(board.id)
    }, `${tile.title} updated.`)
  }

  function remove(tile, index) {
    const before = tiles.map((item) => ({ id: item.id, width: item.width }))
    const kept = { interaction_id: tile.interaction_id, hint: tile.hint, title: tile.title, width: tile.width, height: tile.height }
    run("tile", async () => {
      await api.removeTile(board.id, tile.id)
      return api.getDashboard(board.id)
    }, `${tile.title} removed. The layout was updated.`).then((ok) => {
      if (!ok) return
      setUndo({ title: tile.title, index, kept, before })
      clearTimeout(undoTimer.current)
      undoTimer.current = setTimeout(() => setUndo(null), 12000)
    })
  }

  function undoRemove() {
    const { kept, index, before, title } = undo
    setUndo(null)
    run("tile", async () => {
      const added = await api.addTile(board.id, kept)
      await api.updateTile(board.id, added.id, { position: index })
      for (const item of before) {
        const now = (await api.getDashboard(board.id)).tiles.find((tile) => tile.id === item.id)
        if (now && now.width !== item.width) await api.updateTile(board.id, item.id, { width: item.width })
      }
      return api.getDashboard(board.id)
    }, `${title} put back.`)
  }

  function saveDetails(title, description) {
    return run("details", () => api.updateDashboard(board.id, { title, description }), "Title and description saved.").then((ok) => ok && setDetails(false))
  }

  async function removeBoard() {
    if (!window.confirm(`Delete the dashboard “${board.title}”? The charts stay in their chats.`)) return
    try {
      await api.deleteDashboard(board.id)
      window.location.hash = "#/dashboards"
    } catch (err) {
      setError(err.message)
    }
  }

  return (
    <div className={`board-page${editing ? " editing" : ""}`}>
      <header className="board-head">
        <div className="board-title">
          {details ? (
            <DetailsForm board={board} busy={!!busy} onSave={saveDetails} onCancel={() => setDetails(false)} />
          ) : (
            <>
              <h1>{board.title}</h1>
              {board.description ? <p className="board-about">{board.description}</p> : null}
              <button type="button" className="ghost small" id="edit-details" onClick={() => setDetails(true)}>
                <Icon name="sliders" size={13} /> {board.description ? "Edit title and description" : "Edit title, add a description"}
              </button>
            </>
          )}
          <p className="muted tiny">
            {tiles.length} {tiles.length === 1 ? "chart" : "charts"}
            {board.refreshed_at ? ` · data refreshed ${when(board.refreshed_at)}` : ""}
          </p>
        </div>
        <div className="board-actions">
          <button type="button" className="secondary small" disabled={!!busy || !tiles.length} onClick={() => run("refresh", () => api.refreshDashboard(board.id), "Every chart's query ran again.")}>
            <Icon name="refresh" size={14} /> {busy === "refresh" ? "Refreshing…" : "Refresh data"}
          </button>
          <button
            type="button"
            className="secondary small"
            disabled={!!busy || tiles.length < 2}
            title="Headline numbers first, then trends, breakdowns and tables, each sized for its type, in full rows"
            onClick={() => run("arrange", () => api.arrangeDashboard(board.id), "Laid out: headline numbers first, then trends, breakdowns and tables.")}
          >
            <Icon name="layout" size={14} /> Arrange for me
          </button>
          <button type="button" className={`secondary small${editing ? " on" : ""}`} aria-pressed={editing} onClick={() => setEditing(!editing)}>
            <Icon name="sliders" size={14} /> {editing ? "Done" : "Edit layout"}
          </button>
          {editing ? (
            <>
              <button type="button" className="danger small" onClick={removeBoard}>
                <Icon name="trash" size={14} /> Delete
              </button>
            </>
          ) : null}
        </div>
      </header>
      <p className="sr-only" role="status" aria-live="polite">
        {said}
      </p>
      {error ? <p className="banner" role="alert">{error}</p> : null}
      {undo ? (
        <p className="undo-bar">
          “{undo.title}” removed.
          <button type="button" className="ghost small" onClick={undoRemove}>
            Undo
          </button>
          <button type="button" className="ghost small icon" aria-label="Dismiss" onClick={() => setUndo(null)}>
            <Icon name="close" size={13} />
          </button>
        </p>
      ) : null}
      {tiles.length > board.suggested_tiles ? (
        <p className="hint-note">
          Dashboards are easiest to take in with up to {board.suggested_tiles} charts. Consider moving some to another dashboard.
        </p>
      ) : null}
      {tiles.length === 0 ? (
        <div className="empty-state">
          <h2>No charts yet</h2>
          <p>Ask a question in a chat, then choose Add to dashboard under the chart.</p>
        </div>
      ) : (
        <div className="board">
          {tiles.map((tile, index) => (
            <Tile
              key={tile.id}
              tile={tile}
              index={index}
              count={tiles.length}
              editing={editing}
              busy={!!busy}
              dragging={dragged === index}
              onMove={move}
              onChange={change}
              onRemove={() => remove(tile, index)}
              onDragStart={() => setDragged(index)}
              onDrop={() => drop(index)}
              onDragEnd={() => setDragged(null)}
            />
          ))}
        </div>
      )}
    </div>
  )
}

function DetailsForm({ board, busy, onSave, onCancel }) {
  const [title, setTitle] = useState(board.title)
  const [description, setDescription] = useState(board.description || "")
  const first = useRef(null)
  useEffect(() => first.current?.focus(), [])
  function submit(event) {
    event.preventDefault()
    onSave(title, description)
  }
  return (
    <form className="details-form" onSubmit={submit} onKeyDown={(event) => event.key === "Escape" && onCancel()}>
      <label>
        <span>Title</span>
        <input ref={first} value={title} maxLength={120} required onChange={(event) => setTitle(event.target.value)} />
      </label>
      <label>
        <span>Description</span>
        <textarea
          value={description}
          rows={2}
          maxLength={500}
          placeholder="What this dashboard shows and who it is for. People search for this."
          onChange={(event) => setDescription(event.target.value)}
        />
        <small className="muted">{description.length}/500</small>
      </label>
      <div className="details-actions">
        <button type="submit" className="small" disabled={busy || !title.trim()}>
          Save
        </button>
        <button type="button" className="ghost small" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  )
}

function Tile({ tile, index, count, editing, busy, dragging, onMove, onChange, onRemove, onDragStart, onDrop, onDragEnd }) {
  const chart = tile.chart || {}
  const headingId = `tile-${tile.id}`
  const table = chart.type === "table" || !chart.spec
  const meta = [chart.type ? TYPE_LABELS[chart.type] || chart.type : "", tile.source_name, tile.answered_at ? `as of ${when(tile.answered_at)}` : ""].filter(Boolean)
  return (
    <section
      className={`tile w${tile.width} ${tile.height}${dragging ? " dragging" : ""}`}
      aria-labelledby={headingId}
      draggable={editing}
      onDragStart={editing ? onDragStart : undefined}
      onDragOver={editing ? (event) => event.preventDefault() : undefined}
      onDrop={editing ? onDrop : undefined}
      onDragEnd={editing ? onDragEnd : undefined}
    >
      <header className="tile-head">
        <h2 id={headingId}>{tile.title}</h2>
        <p className="muted tiny">{meta.join(" · ")}</p>
        <button type="button" className="tile-remove" disabled={busy} aria-label={`Remove ${tile.title} from the dashboard`} title="Remove from dashboard" onClick={() => onRemove(tile)}>
          <Icon name="close" size={14} />
        </button>
      </header>
      {editing ? (
        <div className="tile-tools" role="group" aria-label={`Layout of ${tile.title}`}>
          <button type="button" className="ghost small icon" id={`up-${tile.id}`} disabled={busy || index === 0} aria-label={`Move ${tile.title} earlier`} onClick={() => onMove(index, -1, `up-${tile.id}`)}>
            <Icon name="arrowUp" size={14} />
          </button>
          <button type="button" className="ghost small icon" id={`down-${tile.id}`} disabled={busy || index === count - 1} aria-label={`Move ${tile.title} later`} onClick={() => onMove(index, 1, `down-${tile.id}`)}>
            <Icon name="arrowDown" size={14} />
          </button>
          <label>
            <span className="sr-only">Width of {tile.title}</span>
            <select value={tile.width} disabled={busy} onChange={(event) => onChange(tile, { width: Number(event.target.value) })}>
              {WIDTHS.map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </select>
          </label>
          <label>
            <span className="sr-only">Height of {tile.title}</span>
            <select value={tile.height} disabled={busy} onChange={(event) => onChange(tile, { height: event.target.value })}>
              {HEIGHTS.map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </select>
          </label>
          <button
            type="button"
            className="ghost small"
            disabled={busy}
            onClick={() => {
              const title = window.prompt("Chart title", tile.title)
              if (title && title.trim() && title !== tile.title) onChange(tile, { title })
            }}
          >
            Rename
          </button>
        </div>
      ) : null}
      {tile.error ? <p className="tile-error">Could not refresh: {tile.error}</p> : null}
      <div className="tile-body">
        {table ? (
          <DataTable columns={tile.columns} rows={tile.rows} limit={50} />
        ) : (
          <ChartView spec={chart.spec} label={chart.description || tile.title} fill bare />
        )}
      </div>
      {!table ? (
        <details className="alt-text">
          <summary>Text description and data</summary>
          <p>{chart.description}</p>
          {chart.notes?.length ? (
            <ul className="notes">
              {chart.notes.map((note) => (
                <li key={note}>{note}</li>
              ))}
            </ul>
          ) : null}
          <DataTable columns={tile.columns} rows={tile.rows} limit={25} />
        </details>
      ) : null}
    </section>
  )
}
