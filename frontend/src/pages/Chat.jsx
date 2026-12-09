import { useEffect, useLayoutEffect, useRef, useState } from "react"
import { api } from "../api"
import { CardTitle, ChartBody, ChartOptions, DataTable, Feedback, ReviewBadges, ReviewDetails, TypeChips } from "../chart-card"
import { Icon } from "../components"

let nextTurn = 0
const rememberKey = (id) => `chartflow:chat:${id}`

const fromServer = (item) => ({
  id: `saved-${item.interaction_id}`,
  question: item.question,
  status: item.mode === "error" ? "error" : "done",
  error: item.error,
  result: item,
})

function when(stamp) {
  return new Date(stamp).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" })
}

export default function Chat({ id }) {
  const [source, setSource] = useState(null)
  const [chatId, setChatId] = useState(null)
  const [chats, setChats] = useState([])
  const [turns, setTurns] = useState([])
  const [selected, setSelected] = useState(null)
  const [error, setError] = useState("")
  const [busy, setBusy] = useState(false)
  const active = useRef(null)
  const [loading, setLoading] = useState(true)
  const [history, setHistory] = useState(false)
  const end = useRef(null)
  const [staged, setStaged] = useState([])
  const [uploadError, setUploadError] = useState("")

  async function openChat(chat) {
    const saved = await api.getChat(chat)
    setStaged(saved.uploads || [])
    setChatId(chat)
    setTurns(saved.turns.map(fromServer))
    setSelected(null)
    localStorage.setItem(rememberKey(id), chat)
  }

  const refreshChats = () =>
    api
      .listChats(id)
      .then((result) => setChats(result.conversations))
      .catch(() => {})

  useEffect(() => {
    let active = true
    localStorage.setItem("chartflow:last-source", id)
    async function load() {
      try {
        const [next, list] = await Promise.all([api.getSource(id), api.listChats(id)])
        if (!active) return
        setSource(next)
        setChats(list.conversations)
        const remembered = localStorage.getItem(rememberKey(id))
        const target = remembered === "new" ? null : list.conversations.find((chat) => chat.id === remembered) || list.conversations[0]
        if (target) await openChat(target.id)
      } catch (err) {
        if (active) setError(err.message)
      } finally {
        if (active) setLoading(false)
      }
    }
    load()
    return () => {
      active = false
    }
  }, [id])

  const lastStatus = turns[turns.length - 1]?.status
  useLayoutEffect(() => {
    const all = document.querySelectorAll(".thread .turn")
    const latest = all[all.length - 1]
    if (!latest) return undefined
    if (lastStatus !== "done") {
      end.current?.scrollIntoView({ block: "end" })
      return undefined
    }
    // Bring the newest question to the top so a tall chart is read from its start.
    // The chart is drawn a moment later and makes the page taller, so do it again.
    latest.scrollIntoView({ block: "start" })
    const timer = setTimeout(() => latest.scrollIntoView({ block: "start" }), 400)
    return () => clearTimeout(timer)
  }, [turns.length, lastStatus])

  useEffect(() => {
    const onKey = (event) => event.key === "Escape" && setSelected(null)
    window.addEventListener("keydown", onKey)
    return () => window.removeEventListener("keydown", onKey)
  }, [])

  function update(turnId, changes) {
    setTurns((current) => current.map((turn) => (turn.id === turnId ? { ...turn, ...changes } : turn)))
  }

  function updateResult(turnId, changes) {
    setTurns((current) => current.map((turn) => (turn.id === turnId ? { ...turn, result: { ...turn.result, ...changes } } : turn)))
  }

  function stop() {
    const current = active.current
    if (!current) return
    api.stopQuestion(current.requestId).catch(() => {})
    current.controller.abort()
  }

  async function ask(typed) {
    const question = typed || "Chart this data and tell me what stands out."
    const turn = { id: ++nextTurn, question, status: "pending" }
    setTurns((current) => [...current, turn])
    setBusy(true)
    const requestId = crypto.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random().toString(36).slice(2)}`
    const controller = new AbortController()
    active.current = { requestId, controller, turnId: turn.id }
    let polling = true
    const poll = async () => {
      while (polling) {
        await new Promise((resolve) => setTimeout(resolve, 500))
        if (!polling) break
        try {
          const live = await api.questionProgress(requestId)
          if (polling) update(turn.id, { live })
        } catch {
          // Not started yet, or already finished.
        }
      }
    }
    poll()
    try {
      const result = await api.ask(id, { question, request_id: requestId, conversation_id: chatId || undefined, upload_ids: staged.map((item) => item.id) }, controller.signal)
      update(turn.id, { status: "done", result })
      if (result.uploads) setStaged(result.uploads)
      if (result.conversation_id) {
        setChatId(result.conversation_id)
        localStorage.setItem(rememberKey(id), result.conversation_id)
        refreshChats()
      }
    } catch (err) {
      if (controller.signal.aborted) update(turn.id, { status: "stopped" })
      else update(turn.id, { status: "error", error: err.message })
      refreshChats()
    } finally {
      polling = false
      if (active.current?.controller === controller) active.current = null
      setBusy(false)
    }
  }

  async function attach(file) {
    setUploadError("")
    try {
      const staged_ = await api.uploadFile(file.name, await file.text(), chatId)
      setStaged((current) => [...current, staged_])
    } catch (err) {
      setUploadError(`${file.name}: ${err.message}`)
    }
  }

  async function detach(item) {
    try {
      await api.deleteUpload(item.id)
      setStaged((current) => current.filter((other) => other.id !== item.id))
    } catch (err) {
      setUploadError(err.message)
    }
  }

  function newChat() {
    setStaged([])
    setUploadError("")
    setChatId(null)
    setTurns([])
    setSelected(null)
    setHistory(false)
    localStorage.setItem(rememberKey(id), "new")
  }

  async function removeChat(chat) {
    if (!window.confirm(`Delete this chat? ${chat.title}`)) return
    try {
      await api.deleteChat(chat.id)
      if (chat.id === chatId) newChat()
      refreshChats()
    } catch (err) {
      setError(err.message)
    }
  }

  async function switchChat(chat) {
    setHistory(false)
    try {
      await openChat(chat.id)
    } catch (err) {
      setError(err.message)
    }
  }

  if (error && !source) {
    return (
      <main className="chat">
        <div className="chat-main">
          <p className="banner">{error}</p>
        </div>
      </main>
    )
  }
  if (!source || loading) return <main className="chat" />

  const open = selected ? turns.find((turn) => turn.id === selected.turnId) : null

  return (
    <main className={`chat${open ? " with-panel" : ""}`}>
      <div className="chat-main">
        <header className="chat-head">
          <div>
            <h1>{source.name}</h1>
            <p>
              {source.scratchpad
                ? "Temporary: your attached data stays with this chat"
                : `${source.kind_label} · ${source.included_count} ${source.included_count === 1 ? "table" : "tables"}`}
            </p>
          </div>
          <div className="row">
            {chats.length ? (
              <div className="history-wrap">
                <button type="button" className="ghost" onClick={() => setHistory(!history)} aria-expanded={history}>
                  <Icon name="history" /> History
                </button>
                {history ? (
                  <>
                    <div className="history-backdrop" onClick={() => setHistory(false)} />
                    <ul className="history" aria-label="Saved chats">
                      {chats.map((chat) => (
                        <li key={chat.id} className={chat.id === chatId ? "current" : ""}>
                          <button type="button" className="open" onClick={() => switchChat(chat)}>
                            <span className="title">{chat.title}</span>
                            <small>
                              {when(chat.updated_at)} · {chat.turns} {chat.turns === 1 ? "question" : "questions"}
                            </small>
                          </button>
                          <button type="button" className="ghost icon" aria-label={`Delete chat: ${chat.title}`} onClick={() => removeChat(chat)}>
                            <Icon name="trash" size={14} />
                          </button>
                        </li>
                      ))}
                    </ul>
                  </>
                ) : null}
              </div>
            ) : null}
            {turns.length ? (
              <button type="button" className="ghost" onClick={newChat}>
                New chat
              </button>
            ) : null}
            {source.scratchpad ? null : (
              <a className="button ghost" href={`#/ds/${id}/manage`}>
                <Icon name="table" /> Explore data
              </a>
            )}
          </div>
        </header>

        <div className="thread">
          <div className="thread-inner">
            {turns.length === 0 ? <EmptyState source={source} onPick={ask} /> : null}
            {turns.map((turn) => (
              <Turn
                key={turn.id}
                turn={turn}
                sourceId={id}
                active={selected?.turnId === turn.id ? selected.tab : null}
                onOpen={(tab) => setSelected({ turnId: turn.id, tab })}
                onResult={(changes) => updateResult(turn.id, changes)}
              />
            ))}
            <div ref={end} />
          </div>
        </div>

        <Composer onSend={ask} onStop={stop} busy={busy} staged={staged} error={uploadError} onAttach={attach} onDetach={detach} />
      </div>

      {open ? (
        <SidePanel turn={open} tab={selected.tab} onTab={(tab) => setSelected({ turnId: open.id, tab })} onClose={() => setSelected(null)} onResult={(changes) => updateResult(open.id, changes)} />
      ) : null}
    </main>
  )
}

// Plain-language first questions for this data source, written when its tables were read.
function useStarters(source, enabled) {
  const [starters, setStarters] = useState({ questions: [], state: "none" })

  useEffect(() => {
    if (!enabled) return undefined
    let cancelled = false
    let timer = null
    let tries = 0
    const load = () =>
      api
        .starterQuestions(source.id)
        .then((reply) => {
          if (cancelled) return
          setStarters(reply)
          if (reply.state === "generating" && tries++ < 30) timer = setTimeout(load, 3000)
        })
        .catch(() => {})
    setStarters({ questions: [], state: "none" })
    load()
    return () => {
      cancelled = true
      clearTimeout(timer)
    }
  }, [source.id, enabled])

  async function remake() {
    setStarters((current) => ({ ...current, state: "generating" }))
    try {
      setStarters(await api.remakeStarterQuestions(source.id))
    } catch {
      setStarters((current) => ({ ...current, state: current.questions.length ? "ready" : "none" }))
    }
  }

  return [starters, remake]
}

function EmptyState({ source, onPick }) {
  const none = source.included_count === 0 && !source.scratchpad
  const [starters, remake] = useStarters(source, !none && !source.scratchpad)
  if (source.scratchpad) {
    return (
      <div className="empty-state">
        <h2>Chart data you bring</h2>
        <p>
          Attach a CSV with the paperclip, or paste a table into your question. It is analysed on its own, apart from every data source, and only this chat
          can use it. It is removed when the chat is deleted or unused for a while.
        </p>
      </div>
    )
  }
  return (
    <div className="empty-state">
      <h2>{none ? "No tables yet" : `Ask ${source.name} for a chart`}</h2>
      {none ? (
        <p>
          Switch tables on and refresh the catalog in <a href={`#/ds/${source.id}/manage`}>Explore data</a>.
        </p>
      ) : (
        <>
          <p>Describe what you want to see. The chart type is chosen to fit the data that comes back.</p>
          {starters.questions.length ? (
            <div className="starters">
              {starters.questions.map((question) => (
                <button key={question} type="button" className="followup" onClick={() => onPick(question)}>
                  {question}
                </button>
              ))}
            </div>
          ) : null}
          {starters.state === "generating" ? <p className="muted tiny">Looking through your data for ideas…</p> : null}
          {source.can_edit && starters.state !== "generating" && source.kind !== "sample" ? (
            <button type="button" className="ghost" onClick={remake}>
              {starters.questions.length ? "Suggest different questions" : "Suggest some questions"}
            </button>
          ) : null}
        </>
      )}
    </div>
  )
}

function Composer({ onSend, onStop, busy, staged, error, onAttach, onDetach }) {
  const [value, setValue] = useState("")
  const box = useRef(null)
  const picker = useRef(null)

  function files(list) {
    Array.from(list || []).forEach(onAttach)
  }

  useEffect(() => {
    box.current?.focus()
  }, [busy])

  function resize() {
    const element = box.current
    if (!element) return
    element.style.height = "auto"
    element.style.height = `${Math.min(element.scrollHeight, 168)}px`
  }

  function submit() {
    const question = value.trim()
    if ((!question && !staged.length) || busy) return
    onSend(question)
    setValue("")
    requestAnimationFrame(resize)
  }

  function onKeyDown(event) {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault()
      submit()
    }
  }

  return (
    <div
      className="composer-wrap"
      onDragOver={(event) => event.preventDefault()}
      onDrop={(event) => {
        event.preventDefault()
        files(event.dataTransfer.files)
      }}
    >
      {staged.length || error ? (
        <ul className="uploads" aria-label="Uploaded data">
          {staged.map((item) => (
            <li key={item.id} title={item.columns.map((column) => `${column.name} (${column.type})`).join(", ")}>
              <Icon name="table" size={13} />
              <span>
                <strong>{item.table}</strong> · {item.row_count.toLocaleString()} rows
              </span>
              <button type="button" className="ghost icon" aria-label={`Remove ${item.label}`} onClick={() => onDetach(item)}>
                <Icon name="close" size={12} />
              </button>
            </li>
          ))}
          {error ? <li className="bad" role="alert">{error}</li> : null}
        </ul>
      ) : null}
      <div className="composer">
        <input
          ref={picker}
          type="file"
          hidden
          multiple
          accept=".csv,.tsv,.txt,text/csv,text/plain,text/tab-separated-values"
          onChange={(event) => {
            files(event.target.files)
            event.target.value = ""
          }}
        />
        <button type="button" className="ghost icon attach" aria-label="Attach a CSV file" title="Attach a CSV file. It is analysed on its own, in the Scratchpad, and only this chat can use it" onClick={() => picker.current?.click()}>
          <Icon name="attach" />
        </button>
        <textarea
          ref={box}
          rows={1}
          value={value}
          placeholder={staged.length ? "Ask about your uploaded data (analysed on its own, in the Scratchpad)" : "Ask for a chart, e.g. revenue by month by region"}
          aria-label="Question"
          onChange={(event) => {
            setValue(event.target.value)
            resize()
          }}
          onKeyDown={onKeyDown}
          autoFocus
        />
        {busy && onStop ? (
          <button type="button" className="send stop" onClick={onStop} aria-label="Stop" title="Stop this answer">
            <Icon name="stop" />
          </button>
        ) : (
          <button type="button" className="send" onClick={submit} disabled={(!value.trim() && !staged.length) || busy} aria-label="Send">
            <Icon name="send" />
          </button>
        )}
      </div>
      <p className="keys">
        <kbd>Enter</kbd> to send · <kbd>Shift</kbd> + <kbd>Enter</kbd> for a new line · attach or paste a CSV to chart it on its own
      </p>
    </div>
  )
}

function Turn({ turn, sourceId, active, onOpen, onResult }) {
  return (
    <section className="turn" aria-label="Question and answer">
      <p className="question">{(turn.status === "done" && turn.result?.question) || turn.question}</p>
      {turn.status === "done" && turn.result?.uploads?.length ? (
        <p className="used-uploads">
          Used uploaded data: {turn.result.uploads.map((item) => `${item.table} (${item.row_count.toLocaleString()} rows)`).join(", ")}
        </p>
      ) : null}
      <div className="reply">
        {turn.status === "pending" ? <LiveSteps live={turn.live} /> : null}
        {turn.status === "error" ? <p className="banner">{turn.error || "That did not work."}</p> : null}
        {turn.status === "stopped" ? <p className="stopped-note">Stopped. Nothing from this question was saved.</p> : null}
        {turn.status === "done" ? <Reply result={turn.result} sourceId={sourceId} active={active} onOpen={onOpen} onResult={onResult} /> : null}
      </div>
    </section>
  )
}

function Reply({ result, sourceId, active, onOpen, onResult }) {
  const [switching, setSwitching] = useState(false)
  const [error, setError] = useState("")
  const id = result.interaction_id

  useReviewPolling(id, result.review, onResult)

  if (result.mode === "explore" || !result.chart || !result.chart.type) {
    return <Explore result={result} sourceId={sourceId} />
  }

  async function pick(type, changes = {}) {
    setSwitching(true)
    setError("")
    try {
      const fields = result.chart.fields || {}
      const same = type === result.chart.type ? { x: fields.x, y: Array.isArray(fields.y) ? fields.y[0] : fields.y, color: fields.color } : {}
      const next = await api.rechart(id, type, { ...same, ...result.chart.options, ...changes })
      const { accessibility, ...chart } = next
      onResult({ chart, review: result.review ? { ...result.review, checks: accessibility } : result.review, chart_type: chart.type })
    } catch (err) {
      setError(err.message)
    } finally {
      setSwitching(false)
    }
  }

  const chart = result.chart
  return (
    <>
      <article className="chart-card">
        <header>
          <CardTitle chart={chart} />
          <TypeChips chart={chart} onPick={pick} busy={switching} />
        </header>
        <ChartOptions chart={chart} busy={switching} onChange={(changes) => pick(chart.type, changes)} />
        {error ? <p className="banner">{error}</p> : null}
        <ChartBody chart={chart} columns={result.columns} rows={result.rows} />
        <p className="prov">
          {result.row_count} {result.row_count === 1 ? "row" : "rows"}
          {result.truncated ? " (cut at the row limit)" : ""} · {chart.reason}
        </p>
      </article>
      {result.narrative ? <Narrative text={result.narrative} /> : null}
      <div className="actions">
        <button type="button" className={`secondary small ${active === "sql" ? "on" : ""}`} onClick={() => onOpen("sql")}>
          <Icon name="code" size={14} /> SQL
        </button>
        <button type="button" className={`secondary small ${active === "data" ? "on" : ""}`} onClick={() => onOpen("data")}>
          <Icon name="table" size={14} /> Data
        </button>
        <button type="button" className={`secondary small ${active === "checks" ? "on" : ""}`} onClick={() => onOpen("checks")}>
          <Icon name="check" size={14} /> Checks
        </button>
        {chart.type !== "table" ? (
          <>
            <a className="button ghost small" href={`/api/interactions/${id}/image.png`} download>
              <Icon name="download" size={14} /> PNG
            </a>
            <a className="button ghost small" href={`/api/interactions/${id}/image.svg`} download>
              SVG
            </a>
          </>
        ) : null}
        <a className="button ghost small" href={`/api/interactions/${id}/data.csv`} download>
          CSV
        </a>
        <AddToDashboard interactionId={id} chart={chart} />
        <span className="spacer" />
        <Feedback key={id} interactionId={id} initial={result.feedback} />
      </div>
      <ReviewBadges review={result.review} onOpen={() => onOpen("checks")} />
      {result.steps?.length ? <Steps steps={result.steps} /> : null}
    </>
  )
}

// Adds the chart, as it is drawn now, to a new or existing dashboard.
function AddToDashboard({ interactionId, chart }) {
  const [open, setOpen] = useState(false)
  const [boards, setBoards] = useState(null)
  const [target, setTarget] = useState("")
  const [name, setName] = useState("")
  const [title, setTitle] = useState("")
  const [done, setDone] = useState(null)
  const [error, setError] = useState("")
  const formId = `add-${interactionId}`

  async function toggle() {
    const next = !open
    setOpen(next)
    setDone(null)
    setError("")
    if (!next) return
    setTitle(chart.title || "")
    try {
      const reply = await api.listDashboards()
      setBoards(reply.dashboards)
      setTarget(reply.dashboards[0]?.id || "new")
    } catch (err) {
      setError(err.message)
    }
  }

  async function add(event) {
    event.preventDefault()
    setError("")
    try {
      const board = target === "new" ? await api.createDashboard(name) : boards.find((item) => item.id === target)
      const fields = chart.fields || {}
      const hint = { type: chart.type, x: fields.x, y: Array.isArray(fields.y) ? fields.y[0] : fields.y, color: fields.color, ...(chart.options || {}) }
      await api.addTile(board.id, { interaction_id: interactionId, hint, title })
      setDone(board)
      setOpen(false)
    } catch (err) {
      setError(err.message)
    }
  }

  return (
    <>
      <button type="button" className={`secondary small ${open ? "on" : ""}`} aria-expanded={open} aria-controls={formId} onClick={toggle}>
        <Icon name="layout" size={14} /> Add to dashboard
      </button>
      {done ? (
        <span className="saved" role="status">
          Added to <a href={`#/dashboards/${done.id}`}>{done.title}</a>
        </span>
      ) : null}
      {open ? (
        <form id={formId} className="add-board" onSubmit={add}>
          <label>
            <span>Dashboard</span>
            <select value={target} onChange={(event) => setTarget(event.target.value)}>
              {(boards || []).map((item) => (
                <option key={item.id} value={item.id}>
                  {item.title}
                </option>
              ))}
              <option value="new">New dashboard…</option>
            </select>
          </label>
          {target === "new" ? (
            <label>
              <span>New dashboard title</span>
              <input value={name} maxLength={120} required onChange={(event) => setName(event.target.value)} />
            </label>
          ) : null}
          <label>
            <span>Chart title</span>
            <input value={title} maxLength={120} onChange={(event) => setTitle(event.target.value)} />
          </label>
          <button type="submit" className="small" disabled={boards === null || (target === "new" && !name.trim())}>
            Add
          </button>
          {error ? <p className="banner" role="alert">{error}</p> : null}
        </form>
      ) : null}
    </>
  )
}

// The judge runs in the background. Poll until it has finished, then stop.
function useReviewPolling(id, review, onResult) {
  useEffect(() => {
    if (!id || review?.status !== "pending") return undefined
    let active = true
    let tries = 0
    async function poll() {
      try {
        const next = await api.getInteraction(id)
        if (!active) return
        if (next.review && next.review.status !== "pending") {
          // A reviewer that found a better chart has already replaced it on the server.
          return onResult(next.review.chart_changed ? { review: next.review, chart: next.chart, chart_type: next.chart_type } : { review: next.review })
        }
      } catch {
        // keep trying
      }
      if (++tries < 60 && active) setTimeout(poll, 1500)
    }
    const timer = setTimeout(poll, 1000)
    return () => {
      active = false
      clearTimeout(timer)
    }
  }, [id, review?.status])
}

function Narrative({ text }) {
  const [answer, assumptions] = text.split(/\n\nAssumptions: /)
  return (
    <div className="answer">
      <p>{answer}</p>
      {assumptions ? <p className="muted small-text">Assumptions: {assumptions}</p> : null}
    </div>
  )
}

function StepItem({ step }) {
  if (step.type === "describe") return `Looked at ${step.tables.join(", ")}`
  if (step.type === "sql")
    return (
      <>
        {step.purpose || "Checked the data"}
        {step.error ? <span className="issue"> — failed: {step.error}</span> : ` (${step.rows} rows)`}
        <code className="block">{step.sql}</code>
      </>
    )
  if (step.type === "final")
    return (
      <>
        {step.error ? <span className="issue">Final query failed: {step.error}</span> : `Ran the final query (${step.rows} rows)`}
        <code className="block">{step.sql}</code>
      </>
    )
  if (step.type === "chart") return `Chose a ${step.chart_type || ""} chart${step.title ? `: ${step.title}` : ""}`
  if (step.type === "interpret") return step.error ? `Could not write the explanation: ${step.error}` : "Wrote the explanation"
  if (step.type === "error")
    return (
      <>
        <span className="issue">{step.detail}</span>
        {step.reply ? <code className="block">The model said: {step.reply}</code> : null}
      </>
    )
  return null
}

function Steps({ steps }) {
  return (
    <details className="steps-box">
      <summary>How I got here</summary>
      <ol>
        {steps.map((step, index) => (
          <li key={index}>
            <StepItem step={step} />
          </li>
        ))}
      </ol>
    </details>
  )
}

const seconds = (ms) => `${(ms / 1000).toFixed(1)} s`

// The question's steps as they happen: each finished step, then what it is doing now.
function LiveSteps({ live }) {
  const steps = live?.steps || []
  return (
    <div className="live-steps" role="status" aria-live="polite">
      {steps.length ? (
        <ol>
          {steps.map((step, index) => (
            <li key={index}>
              <StepItem step={step} />
              <small className="when"> {seconds(step.at_ms)}</small>
            </li>
          ))}
        </ol>
      ) : null}
      <div className="now">
        <div className="thinking" aria-hidden="true">
          <span />
          <span />
          <span />
        </div>
        <span>
          {live?.detail || "Starting"}
          {live && !live.done ? <small className="when"> {seconds(live.phase_ms)}</small> : null}
        </span>
      </div>
      {live?.sql ? <code className="block">{live.sql}</code> : null}
    </div>
  )
}

function Explore({ result, sourceId }) {
  const tables = result.tables || []
  return (
    <div className="answer">
      <p>{result.narrative || result.error}</p>
      {tables.length ? (
        <div className="cards">
          {tables.map((table) => (
            <a key={table.id} className="table-card" href={`#/ds/${sourceId}/manage`}>
              <strong>{table.qualified || `${table.schema}.${table.table}`}</strong>
              <small>{table.columns.map((column) => column.name).join(", ")}</small>
            </a>
          ))}
        </div>
      ) : null}
    </div>
  )
}

function SidePanel({ turn, tab, onTab, onClose, onResult }) {
  const result = turn.result
  const [reviewing, setReviewing] = useState(false)
  const [error, setError] = useState("")

  async function judge() {
    setReviewing(true)
    setError("")
    try {
      onResult({ review: await api.review(result.interaction_id) })
    } catch (err) {
      setError(err.message)
    } finally {
      setReviewing(false)
    }
  }

  return (
    <aside className="side" aria-label="Details">
      <header>
        <div className="tabs" role="tablist">
          {[
            ["sql", "SQL"],
            ["data", "Data"],
            ["checks", "Checks"],
          ].map(([key, label]) => (
            <button key={key} type="button" role="tab" aria-selected={tab === key} className={tab === key ? "on" : ""} onClick={() => onTab(key)}>
              {label}
            </button>
          ))}
        </div>
        <button type="button" className="ghost icon" onClick={onClose} aria-label="Close details">
          <Icon name="close" />
        </button>
      </header>
      <div className="side-body">
        <p className="muted small-text">{turn.question}</p>
        {error ? <p className="banner">{error}</p> : null}
        {tab === "sql" ? <SqlView sql={result.sql} dialect={result.dialect || result.data_source?.dialect} /> : null}
        {tab === "data" ? <DataTable columns={result.columns || []} rows={result.rows || []} /> : null}
        {tab === "checks" ? <ReviewDetails review={result.review} interactionId={result.interaction_id} onReview={judge} reviewing={reviewing} /> : null}
      </div>
    </aside>
  )
}

function SqlView({ sql, dialect }) {
  const [copied, setCopied] = useState(false)
  if (!sql) return <p className="muted">No SQL for this answer.</p>
  async function copy() {
    try {
      await navigator.clipboard.writeText(sql)
      setCopied(true)
      setTimeout(() => setCopied(false), 1500)
    } catch {
      // clipboard needs a secure context
    }
  }
  return (
    <>
      <div className="row">
        {dialect ? <span className="badge">{dialect}</span> : null}
        <button type="button" className="secondary small" onClick={copy}>
          {copied ? "Copied" : "Copy"}
        </button>
      </div>
      <pre className="snippet-code sql">{sql}</pre>
    </>
  )
}
