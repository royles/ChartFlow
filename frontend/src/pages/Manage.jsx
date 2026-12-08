import { useEffect, useMemo, useRef, useState } from "react"
import { api } from "../api"
import { CardTitle, ChartBody, DataTable, Feedback, ReviewBadges, TypeChips } from "../chart-card"
import { Field, Icon, Sharing, SharingBadge } from "../components"
import TableCards, { SchemaInsights } from "./SchemaCards"
import ConnectionForm, { adoptConfig, normalise } from "./ConnectionForm"

const TABS = [
  ["tables", "Tables and data"],
  ["builder", "Chart builder"],
  ["settings", "Settings"],
]

export default function Manage({ id, user, admin, onChange }) {
  const [source, setSource] = useState(null)
  const [tables, setTables] = useState([])
  const [tab, setTab] = useState("tables")
  const [error, setError] = useState("")

  const reload = () =>
    Promise.all([api.getSource(id), api.listTables(id)])
      .then(([next, list]) => {
        setSource(next)
        setTables(list.tables)
        onChange?.()
      })
      .catch((err) => setError(err.message))

  useEffect(() => {
    reload()
  }, [id])

  if (error && !source) return <main className="workspace"><p className="banner">{error}</p></main>
  if (!source) return <main className="workspace"><p className="muted">Loading…</p></main>

  return (
    <main className="workspace">
      <div className="section-head">
        <p className="crumb">
          <a href={`#/ds/${id}`}>
            <Icon name="chevronLeft" size={14} /> Back to chat
          </a>
        </p>
        <h1>{source.name}</h1>
        <p>
          {user?.username ? <SharingBadge item={source} me={user.username} /> : null} {source.kind_label} · {source.dialect} dialect · {source.included_count} of {source.table_count} tables on
          {source.refreshed_at ? ` · catalog refreshed ${new Date(source.refreshed_at).toLocaleString()}` : ""}
        </p>
      </div>
      <div className="tabs" role="tablist">
        {TABS.filter(([key]) => key !== "settings" || source.can_edit).map(([key, label]) => (
          <button key={key} type="button" role="tab" aria-selected={tab === key} className={tab === key ? "on" : ""} onClick={() => setTab(key)}>
            {label}
          </button>
        ))}
      </div>
      {tab === "tables" ? <Tables source={source} tables={tables} setTables={setTables} reload={reload} /> : null}
      {tab === "builder" ? <Builder source={source} tables={tables.filter((table) => table.included)} /> : null}
      {tab === "settings" && source.can_edit ? <Settings source={source} reload={reload} user={user} admin={admin} /> : null}
    </main>
  )
}

function Tables({ source, tables, setTables, reload }) {
  const [filter, setFilter] = useState("")
  const [error, setError] = useState("")
  const [job, setJob] = useState(null)
  const [schema, setSchema] = useState(null)
  const [inferring, setInferring] = useState(false)
  const timer = useRef(null)
  const shown = useMemo(() => {
    const word = filter.trim().toLowerCase()
    return word ? tables.filter((table) => `${table.schema}.${table.table} ${table.description}`.toLowerCase().includes(word)) : tables
  }, [tables, filter])

  useEffect(() => () => clearInterval(timer.current), [])

  const loadSchema = () => api.schema(source.id).then(setSchema).catch(() => setSchema(null))
  useEffect(() => {
    if (tables.length) loadSchema()
    else setSchema(null)
  }, [source.id, tables.length])

  async function changeSchema(call) {
    try {
      setSchema(await call())
    } catch (err) {
      setError(err.message)
    }
  }

  async function infer() {
    setInferring(true)
    await changeSchema(() => api.inferSchema(source.id))
    setInferring(false)
  }

  async function refresh() {
    const jobId = crypto.randomUUID()
    setError("")
    setJob({ phase: "listing", label: source.name, tables: 0, described: 0 })
    timer.current = setInterval(() => api.progress(jobId).then(setJob).catch(() => {}), 700)
    try {
      await api.refreshCatalog(source.id, jobId)
      await reload()
      await loadSchema()
    } catch (err) {
      setError(err.message)
    } finally {
      clearInterval(timer.current)
      setJob(null)
    }
  }

  async function toggle(table) {
    try {
      const next = await api.updateTable(source.id, table.id, { included: !table.included })
      setTables((current) => current.map((item) => (item.id === table.id ? next : item)))
      reload()
    } catch (err) {
      setError(err.message)
    }
  }

  async function setAll(included) {
    try {
      setTables((await api.setAllTables(source.id, included)).tables)
      reload()
    } catch (err) {
      setError(err.message)
    }
  }

  async function describe(table, description) {
    if (description === table.description) return
    try {
      const next = await api.updateTable(source.id, table.id, { description })
      setTables((current) => current.map((item) => (item.id === table.id ? next : item)))
    } catch (err) {
      setError(err.message)
    }
  }

  const editable = source.can_edit
  return (
    <section className="panel">
      <div className="toolbar">
        <input className="grow" type="search" aria-label="Filter tables" placeholder="Filter tables" value={filter} onChange={(event) => setFilter(event.target.value)} />
        {editable ? (
          <>
            <button type="button" className="secondary" onClick={() => setAll(true)} disabled={!tables.length}>
              All on
            </button>
            <button type="button" className="secondary" onClick={() => setAll(false)} disabled={!tables.length}>
              All off
            </button>
            <button type="button" onClick={refresh} disabled={Boolean(job)}>
              <Icon name="refresh" size={14} /> {job ? "Refreshing…" : "Refresh catalog"}
            </button>
          </>
        ) : null}
      </div>
      <p className="hint">
        Only tables that are on can be read by the chat, the chart builder and agents. Descriptions help the data finder and
        the LLM pick the right table.
        {editable ? "" : ` This data source belongs to ${source.owner}, so only they or an admin can change which tables are on.`}
      </p>
      {job ? <Tracker job={job} /> : null}
      {error ? <p className="banner">{error}</p> : null}
      {tables.length === 0 && !job ? <p className="muted empty-note">No tables yet. Refresh the catalog to read them from the warehouse.</p> : null}
      <SchemaInsights schema={schema} tables={tables} editable={editable} busy={inferring} onInfer={infer} onLink={(link, status) => changeSchema(() => api.setSchemaLink(source.id, link.id, status))} />
      <TableCards
        tables={shown}
        schema={schema}
        editable={editable}
        onToggle={toggle}
        onDescribe={describe}
        onLayer={(table, layer) => changeSchema(() => api.setTableLayer(source.id, table.id, layer))}
        renderDetail={(table) => <TableDetail source={source} table={table} />}
      />
    </section>
  )
}

function Tracker({ job }) {
  const total = job.tables || 0
  const width = job.phase === "describing" && total ? Math.round((job.described / total) * 100) : 0
  return (
    <div className="tracker" role="status">
      <div className="tracker-head">
        <strong>{job.phase === "listing" ? "Listing tables…" : `Reading columns ${job.described} of ${total}`}</strong>
        <span className="muted">{job.current}</span>
      </div>
      <div className={`meter ${job.phase === "listing" ? "busy" : ""}`}>
        <span style={{ width: `${width}%` }} />
      </div>
    </div>
  )
}

function TableDetail({ source, table }) {
  const [preview, setPreview] = useState(null)
  const [values, setValues] = useState(null)
  const [error, setError] = useState("")
  const [busy, setBusy] = useState("")

  async function loadPreview() {
    setBusy("preview")
    setError("")
    try {
      setPreview(await api.preview(source.id, table.id, 25))
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy("")
    }
  }

  async function loadValues(column) {
    setBusy(column)
    setError("")
    try {
      setValues(await api.columnValues(source.id, table.id, column))
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy("")
    }
  }

  return (
    <div className="table-detail">
      <div className="columns-list" role="group" aria-label="Columns">
        {table.columns.map((column) => (
          <button key={column.name} type="button" className={`chip ${values?.column === column.name ? "on" : ""}`} onClick={() => loadValues(column.name)} disabled={busy === column.name} title={column.comment || "Show common values"}>
            {column.name} <small>{column.type}</small>
          </button>
        ))}
      </div>
      {error ? <p className="banner">{error}</p> : null}
      {values ? (
        <div className="values">
          <p className="muted small-text">
            <strong>{values.column}</strong> ({values.type})
            {values.stats ? ` · ${values.stats.non_null} of ${values.stats.total} filled · from ${String(values.stats.min_value)} to ${String(values.stats.max_value)}` : ""}
          </p>
          <DataTable columns={[{ name: "value" }, { name: "rows" }]} rows={values.values} limit={20} />
        </div>
      ) : (
        <p className="hint">Choose a column to see its most common values and range.</p>
      )}
      <div className="row">
        <button type="button" className="secondary small" onClick={loadPreview} disabled={busy === "preview"}>
          {busy === "preview" ? "Loading…" : preview ? "Reload rows" : "Preview rows"}
        </button>
        {preview ? <span className="muted tiny">{preview.rows.length} rows in {preview.elapsed_ms} ms</span> : null}
      </div>
      {preview ? <DataTable columns={preview.columns} rows={preview.rows} limit={25} /> : null}
    </div>
  )
}

const AGGREGATES = [
  ["sum", "Sum"],
  ["avg", "Average"],
  ["count", "Count of rows"],
  ["count_distinct", "Count of different values"],
  ["min", "Smallest"],
  ["max", "Largest"],
]
const GRAINS = ["", "day", "week", "month", "quarter", "year"]
// Which column kinds each measure accepts. Counting works on anything.
const MEASURE_KINDS = { sum: ["numeric"], avg: ["numeric"], min: ["numeric", "temporal"], max: ["numeric", "temporal"] }
const measureColumns = (table, aggregate) => {
  const kinds = MEASURE_KINDS[aggregate]
  return (table?.columns || []).filter((column) => !kinds || kinds.includes(column.kind))
}

// Pick a table, a measure and a way to group it; the SQL is written in the source's dialect, and can be edited.
function Builder({ source, tables }) {
  const [tableId, setTableId] = useState(tables[0]?.id || "")
  const table = tables.find((item) => item.id === tableId)
  const [form, setForm] = useState({ measure: "", aggregate: "sum", dimension: "", grain: "month" })
  const [sql, setSql] = useState("")
  const [question, setQuestion] = useState("")
  const [result, setResult] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")

  useEffect(() => {
    if (!table) return
    const isKey = (column) => /(^id$|_id$|^key$|_key$)/i.test(column.name)
    const numbers = table.columns.filter((column) => column.kind === "numeric" && !isKey(column))
    const dates = table.columns.find((column) => column.kind === "temporal")
    const labels = table.columns.find((column) => column.kind !== "numeric" && column.kind !== "temporal")
    setForm({
      measure: numbers[0]?.name || "",
      aggregate: numbers.length ? "sum" : "count",
      dimension: dates?.name || labels?.name || "",
      grain: dates ? "month" : "",
    })
  }, [tableId])

  const column = table?.columns.find((item) => item.name === form.dimension)
  const isDate = column?.kind === "temporal"
  const measures = measureColumns(table, form.aggregate)

  function pickAggregate(aggregate) {
    const fits = measureColumns(table, aggregate).some((item) => item.name === form.measure)
    setForm({ ...form, aggregate, measure: fits || aggregate === "count" ? form.measure : "" })
  }

  async function write() {
    setError("")
    try {
      const out = await api.builder(source.id, { table_id: tableId, ...form, grain: isDate ? form.grain : "" })
      setSql(out.sql)
      return out.sql
    } catch (err) {
      setError(err.message)
      return null
    }
  }

  // Every change to the fields writes the SQL again. The form follows the table a moment after it changes, so wait
  // until its columns belong to this table.
  const current = Boolean(table) && [form.measure, form.dimension].every((name) => !name || table.columns.some((item) => item.name === name))
  useEffect(() => {
    if (!current) return
    let stale = false
    const timer = setTimeout(async () => {
      try {
        const out = await api.builder(source.id, { table_id: tableId, ...form, grain: isDate ? form.grain : "" })
        if (!stale) {
          setSql(out.sql)
          setError("")
          run("auto", out.sql)
        }
      } catch (err) {
        if (!stale) setError(err.message)
      }
    }, 200)
    return () => {
      stale = true
      clearTimeout(timer)
    }
  }, [tableId, form, isDate, current])

  const drawing = useRef(0)
  async function run(type = "auto", text = sql) {
    const query = text || (await write())
    if (!query) return
    const turn = ++drawing.current
    setBusy(true)
    setError("")
    try {
      const out = await api.chart(source.id, { sql: query, type, question })
      if (turn === drawing.current) setResult(out)
    } catch (err) {
      if (turn === drawing.current) setError(err.message)
    } finally {
      if (turn === drawing.current) setBusy(false)
    }
  }

  if (!tables.length) return <section className="panel"><p className="muted">Switch some tables on first.</p></section>

  return (
    <div className="columns builder">
      <section className="panel">
        <h2>Build a query</h2>
        <Field label="Table">
          <select value={tableId} onChange={(event) => setTableId(event.target.value)}>
            {tables.map((item) => (
              <option key={item.id} value={item.id}>
                {item.schema}.{item.table}
              </option>
            ))}
          </select>
        </Field>
        <div className="split">
          <Field label="Measure">
            <select value={form.aggregate} onChange={(event) => pickAggregate(event.target.value)}>
              {AGGREGATES.map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </select>
          </Field>
          <Field label="of column" hint={MEASURE_KINDS[form.aggregate] ? `Only ${MEASURE_KINDS[form.aggregate].join(" or ")} columns fit ${form.aggregate}.` : ""}>
            <select value={form.measure} onChange={(event) => setForm({ ...form, measure: event.target.value })} disabled={form.aggregate === "count"}>
              <option value="">(rows)</option>
              {measures.map((item) => (
                <option key={item.name} value={item.name}>
                  {item.name} ({item.type})
                </option>
              ))}
            </select>
          </Field>
        </div>
        <div className="split">
          <Field label="Grouped by">
            <select value={form.dimension} onChange={(event) => setForm({ ...form, dimension: event.target.value })}>
              <option value="">(nothing)</option>
              {table?.columns.map((item) => (
                <option key={item.name} value={item.name}>
                  {item.name}
                </option>
              ))}
            </select>
          </Field>
          <Field label="Date grain">
            <select value={isDate ? form.grain : ""} onChange={(event) => setForm({ ...form, grain: event.target.value })} disabled={!isDate}>
              {GRAINS.map((grain) => (
                <option key={grain} value={grain}>
                  {grain || "(none)"}
                </option>
              ))}
            </select>
          </Field>
        </div>
        <Field label={`SQL (${source.dialect})`} hint="Written, and charted, from the fields above whenever they change. Edit freely, then run: one SELECT, on tables that are switched on.">
          <textarea className="sql-box" rows={9} value={sql} onChange={(event) => setSql(event.target.value)} spellCheck={false} />
        </Field>
        <Field label="What is this for? (optional)" hint="Helps pick the chart, e.g. “share of revenue” suggests a donut.">
          <input value={question} onChange={(event) => setQuestion(event.target.value)} />
        </Field>
        <button type="button" onClick={() => run()} disabled={busy}>
          {busy ? "Drawing…" : "Run and chart"}
        </button>
        {error ? <p className="banner">{error}</p> : null}
      </section>
      <section className="panel">
        {result ? (
          <article className="chart-card flat">
            <header>
              <CardTitle chart={result.chart} />
              <TypeChips chart={result.chart} busy={busy} onPick={(type) => run(type, result.sql)} />
            </header>
            <ChartBody chart={result.chart} columns={result.columns} rows={result.rows} />
            <p className="prov">
              {result.row_count} rows · {result.chart.reason}
            </p>
            <div className="actions">
              <a className="button ghost small" href={`/api/interactions/${result.interaction_id}/image.png`} download>
                <Icon name="download" size={14} /> PNG
              </a>
              <a className="button ghost small" href={`/api/interactions/${result.interaction_id}/image.svg`} download>
                SVG
              </a>
              <a className="button ghost small" href={`/api/interactions/${result.interaction_id}/data.csv`} download>
                CSV
              </a>
              <span className="spacer" />
              <Feedback key={result.interaction_id} interactionId={result.interaction_id} />
            </div>
            <ReviewBadges review={{ checks: result.accessibility }} />
          </article>
        ) : (
          <p className="muted empty-note">The chart appears here.</p>
        )}
      </section>
    </div>
  )
}

function Settings({ source, reload, user, admin }) {
  const sample = source.kind === "sample"
  const [visibility, setVisibility] = useState(source.visibility)
  const [owner, setOwner] = useState(source.owner)
  const [users, setUsers] = useState(null)
  useEffect(() => {
    if (admin && user?.username) api.users().then((reply) => setUsers(reply.users)).catch(() => setUsers(null))
  }, [admin, user])
  const [name, setName] = useState(source.name)
  const [description, setDescription] = useState(source.description)
  const [config, setConfig] = useState(adoptConfig(source.kind, source.config))
  const [secrets, setSecrets] = useState({ password: "", token: "" })
  const [clear, setClear] = useState([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")
  const [notice, setNotice] = useState("")

  async function save(event) {
    event.preventDefault()
    setBusy(true)
    setError("")
    setNotice("")
    try {
      const payload = { name, description, visibility, ...(users ? { owner } : {}) }
      if (!sample) Object.assign(payload, { config: normalise(config, Boolean(config.data_connection)), secrets, clear })
      await api.updateSource(source.id, payload)
      setSecrets({ password: "", token: "" })
      setClear([])
      setNotice("Saved. Refresh the catalog if the schemas changed.")
      await reload()
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  async function remove() {
    if (!window.confirm(`Delete ${source.name}? Its chats and settings are removed. The warehouse itself is not touched.`)) return
    try {
      await api.deleteSource(source.id)
      window.location.hash = "#/"
      window.location.reload()
    } catch (err) {
      setError(err.message)
    }
  }

  return (
    <form className="workspace narrow" onSubmit={save}>
      {error ? <p className="banner">{error}</p> : null}
      {notice ? <p className="notice">{notice}</p> : null}
      <section className="panel">
        <Field label="Name">
          <input value={name} onChange={(event) => setName(event.target.value)} maxLength={80} required />
        </Field>
        <Field label="Description">
          <input value={description} onChange={(event) => setDescription(event.target.value)} maxLength={500} />
        </Field>
        {user?.username ? (
          <Sharing noun="data source" value={visibility} onChange={setVisibility} owner={owner} users={users} onOwner={setOwner} />
        ) : null}
      </section>
      {sample ? (
        <p className="hint">The sample warehouse is a local DuckDB file with made-up retail data. It has no connection settings.</p>
      ) : (
        <section className="panel">
          <h2>Connection</h2>
          <ConnectionForm
            kind={source.kind}
            config={config}
            setConfig={setConfig}
            secrets={secrets}
            setSecrets={setSecrets}
            secretsSet={{ password: source.password_set, token: source.token_set }}
            sourceId={source.id}
            clear={clear}
            setClear={setClear}
            appCredentials={source.app_credentials}
            visibility={visibility}
          />
        </section>
      )}
      <div className="row">
        <button type="submit" disabled={busy}>
          {busy ? "Saving…" : "Save"}
        </button>
        <span className="spacer" />
        <button type="button" className="danger" onClick={remove}>
          Delete data source
        </button>
      </div>
    </form>
  )
}
