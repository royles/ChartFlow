import { useEffect, useId, useRef, useState } from "react"
import { api } from "../api"
import { Field } from "../components"

const AUTH = {
  impala: [
    ["ldap", "User name and workload password"],
    ["jwt", "JWT token"],
    ["none", "No authentication"],
  ],
  trino: [
    ["basic", "User name and password"],
    ["jwt", "JWT token"],
    ["none", "No authentication"],
  ],
}

export const emptyConfig = (kind) => ({
  host: "",
  port: 443,
  http_path: kind === "impala" ? "cliservice" : "",
  database: "",
  catalog: "",
  schema: "",
  schemas: "",
  username: "",
  auth: kind === "impala" ? "ldap" : "basic",
  use_ssl: true,
  verify_ssl: true,
  data_connection: "",
  do_as: false,
  do_as_name: "exact",
})

export function adoptConfig(kind, config) {
  return { ...emptyConfig(kind), ...config, schemas: (config?.schemas || []).join(", ") }
}

// Names the warehouse can list (catalogs, schemas, databases). The list is read with the form's own connection
// details, on first focus or on request, and becomes a drop-down; until then, or if it can't be read, the name is typed.
function useChoices({ what, kind, config, secrets, sourceId, useConnection, ready, why }) {
  const [state, setState] = useState({ status: "idle", names: [], detail: "" })
  const stamp = JSON.stringify([what, kind, config.host, config.port, config.http_path, config.auth, config.username, config.data_connection, useConnection, config.use_ssl, config.verify_ssl, what === "schemas" ? config.catalog : "", config.do_as])
  const last = useRef(stamp)
  const current = useRef(0)

  useEffect(() => {
    if (last.current !== stamp) {
      last.current = stamp
      current.current += 1
      setState({ status: "idle", names: [], detail: "" })
    }
  }, [stamp])

  async function load() {
    if (!ready) return setState({ status: "idle", names: [], detail: why })
    const ticket = ++current.current
    setState((before) => ({ ...before, status: "loading", detail: "" }))
    try {
      const reply = await api.connectionChoices({ id: sourceId, kind, what, config: normalise(config, useConnection), secrets })
      if (ticket !== current.current) return
      setState({ status: reply.ok ? "loaded" : "failed", names: reply.names || [], detail: reply.ok ? "" : reply.detail })
    } catch (err) {
      if (ticket === current.current) setState({ status: "failed", names: [], detail: err.message })
    }
  }
  return { ...state, load }
}

function LoadButton({ choices, label }) {
  return (
    <button type="button" className="ghost small" disabled={choices.status === "loading"} onClick={choices.load}>
      {choices.status === "loading" ? "Reading…" : choices.status === "loaded" ? "Reload" : label}
    </button>
  )
}

function Status({ choices, noun }) {
  if (choices.status === "loaded") return <span className="muted tiny" role="status">{choices.names.length} {noun} found.</span>
  if (choices.status === "loading") return <span className="muted tiny" role="status">Asking the warehouse…</span>
  if (choices.detail) return <span className="muted tiny" role="status">Could not list {noun}: {choices.detail} You can type the name instead.</span>
  return null
}

// One name: a drop-down once the warehouse has listed them, a text box before that.
function PickOne({ value, onPick, choices, placeholder, noun, optional, label }) {
  const id = useId()
  const names = choices.names.includes(value) || !value ? choices.names : [value, ...choices.names]
  return (
    <>
      <span className="pick-row">
        {choices.status === "loaded" ? (
          <select id={id} aria-label={label} value={value} onChange={(event) => onPick(event.target.value)}>
            {optional || !value ? <option value="">{optional ? "(none)" : `Choose a ${noun}`}</option> : null}
            {names.map((name) => (
              <option key={name} value={name}>
                {name}
              </option>
            ))}
          </select>
        ) : (
          <input id={id} aria-label={label} value={value} placeholder={placeholder} onFocus={() => choices.status === "idle" && choices.load()} onChange={(event) => onPick(event.target.value)} />
        )}
        <LoadButton choices={choices} label={`List ${noun}s`} />
      </span>
      <Status choices={choices} noun={`${noun}s`} />
    </>
  )
}

// Several names: a list of check boxes once listed, a comma-separated box before that.
function PickMany({ value, onPick, choices, noun }) {
  const chosen = value.split(",").map((item) => item.trim()).filter(Boolean)
  const names = [...choices.names, ...chosen.filter((name) => !choices.names.includes(name))]
  const toggle = (name) => onPick((chosen.includes(name) ? chosen.filter((item) => item !== name) : [...chosen, name]).join(", "))
  return (
    <>
      <span className="pick-row">
        {choices.status === "loaded" ? (
          <fieldset className="pick-many">
            <legend className="sr-only">{noun}s to read</legend>
            {names.map((name) => (
              <label key={name} className="inline-check">
                <input type="checkbox" checked={chosen.includes(name)} onChange={() => toggle(name)} /> {name}
              </label>
            ))}
          </fieldset>
        ) : (
          <input value={value} placeholder="sales, marketing" onFocus={() => choices.status === "idle" && choices.load()} onChange={(event) => onPick(event.target.value)} />
        )}
        <LoadButton choices={choices} label={`List ${noun}s`} />
      </span>
      <Status choices={choices} noun={`${noun}s`} />
    </>
  )
}

function Result({ result }) {
  return (
    <p className={`result ${result.ok ? "ok" : "fail"}`} role="status">
      <strong>{result.ok ? "Connected" : "Failed"}</strong>
      {result.latency_ms ? ` · ${result.latency_ms} ms` : ""} · {result.detail}
    </p>
  )
}

// The connection details for one data source. Secrets are only ever typed here, never shown back.
export default function ConnectionForm({ kind, config, setConfig, secrets, setSecrets, secretsSet, sourceId, clear, setClear, appCredentials = true, visibility }) {
  const [useConnection, setUseConnection] = useState(Boolean(config.data_connection))
  const [test, setTest] = useState(null)
  const [testing, setTesting] = useState(false)
  const [lastTest, setLastTest] = useState(null)
  const set = (name) => (event) => {
    const value = event.target.type === "checkbox" ? event.target.checked : event.target.value
    setConfig((current) => ({ ...current, [name]: value }))
    setTest(null)
  }
  const [pasted, setPasted] = useState("")
  const auth = config.auth

  async function fromUrl(value) {
    setPasted("")
    try {
      const found = await api.parseJdbc(value)
      setConfig((current) => ({ ...current, ...found, port: found.port || current.port }))
      setPasted(`Filled in from the URL: ${Object.keys(found).join(", ").replace("http_path", "HTTP path").replace("use_ssl", "TLS")}.`)
    } catch (err) {
      setPasted(err.message)
    }
    setTest(null)
  }
  const password = auth === "ldap" || auth === "basic"
  const direct = !(kind === "impala" && useConnection)
  const reachable = kind === "impala" && useConnection ? Boolean(config.data_connection) : Boolean(config.host)
  const base = { kind, config, secrets, sourceId, useConnection }
  const noun = kind === "impala" ? "database" : "schema"
  const catalogs = useChoices({ ...base, what: "catalogs", ready: reachable, why: "Enter the host first." })
  const schemas = useChoices({ ...base, what: "schemas", ready: reachable && (kind !== "trino" || Boolean(config.catalog)), why: kind === "trino" && !config.catalog ? "Choose a catalog first." : "Enter the host first." })
  const pick = (name) => (value) => {
    setConfig((current) => ({ ...current, [name]: value }))
    setTest(null)
  }

  async function runTest() {
    setTesting(true)
    setTest(null)
    try {
      const result = await api.testConnection({ id: sourceId, kind, config: normalise(config, useConnection), secrets })
      setTest(result)
      setLastTest(result)
    } catch (err) {
      setTest({ ok: false, detail: err.message })
      setLastTest({ ok: false, detail: err.message })
    } finally {
      setTesting(false)
    }
  }

  const toggleClear = (name) => setClear((current) => (current.includes(name) ? current.filter((item) => item !== name) : [...current, name]))

  return (
    <>
      {kind === "impala" && (appCredentials || useConnection) ? (
        <label className="inline-check">
          <input
            type="checkbox"
            checked={useConnection}
            onChange={(event) => {
              setUseConnection(event.target.checked)
              setTest(null)
            }}
          />
          Use a Cloudera AI data connection (the project already holds the credentials)
        </label>
      ) : null}

      {kind === "impala" && useConnection ? (
        <Field label="Data connection name" hint="The name of the data connection in this Cloudera AI project.">
          <input value={config.data_connection} onChange={set("data_connection")} placeholder="cdw-impala" />
        </Field>
      ) : null}

      {direct ? (
        <>
          <div className="split">
            <Field
              label="Host"
              hint={
                pasted ||
                (kind === "impala"
                  ? "The host name from the warehouse's JDBC URL (Impala or Hive virtual warehouse, or Data Hub), without https://. Or paste the whole JDBC URL here."
                  : "Trino coordinator host, without https://.")
              }
            >
              <input
                value={config.host}
                onChange={(event) => (kind === "impala" && /^jdbc:/i.test(event.target.value.trim()) ? fromUrl(event.target.value) : set("host")(event))}
                placeholder="coordinator-abc.dw-env.example.cloudera.site"
              />
            </Field>
            <Field label="Port">
              <input type="number" min={1} max={65535} value={config.port} onChange={set("port")} />
            </Field>
          </div>
          {kind === "impala" ? (
            <div className="split">
              <Field label="HTTP path" hint="cliservice for a Data Warehouse virtual warehouse. For Data Hub use the httpPath in its JDBC URL, e.g. my-cluster/cdp-proxy-api/hive.">
                <input value={config.http_path} onChange={set("http_path")} placeholder="cliservice" />
              </Field>
              <Field label="Database" hint="Default database. Focus the box to list the databases.">
                <PickOne label="Database" value={config.database} onPick={pick("database")} choices={schemas} placeholder="default" noun="database" optional />
              </Field>
            </div>
          ) : (
            <div className="split">
              <Field label="Catalog" hint="Focus the box to list the catalogs.">
                <PickOne label="Catalog" value={config.catalog} onPick={pick("catalog")} choices={catalogs} placeholder="hive" noun="catalog" />
              </Field>
              <Field label="Schema" hint="Optional default schema.">
                <PickOne label="Schema" value={config.schema} onPick={pick("schema")} choices={schemas} placeholder="default" noun="schema" optional />
              </Field>
            </div>
          )}
          <Field label="Authentication">
            <select value={auth} onChange={set("auth")}>
              {AUTH[kind].map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </select>
          </Field>
          {auth !== "none" && !(auth === "jwt" && kind === "impala") ? (
            <Field label="User name">
              <input value={config.username} onChange={set("username")} autoComplete="off" />
            </Field>
          ) : null}
          {password ? (
            <Field
              label="Password"
              hint={`Stored on the server with owner-only permissions.${appCredentials ? " CDW_PASSWORD from the environment is used if left empty." : ""}`}
            >
              <input
                type="password"
                value={secrets.password}
                onChange={(event) => setSecrets({ ...secrets, password: event.target.value })}
                autoComplete="new-password"
                placeholder={secretsSet?.password ? "Saved. Type to replace." : "Not set"}
              />
              {sourceId && secretsSet?.password ? (
                <span className="inline">
                  <input type="checkbox" checked={clear.includes("password")} onChange={() => toggleClear("password")} /> Remove the saved password on save
                </span>
              ) : null}
            </Field>
          ) : null}
          {auth === "jwt" ? (
            <Field label="JWT token" hint={appCredentials ? "CDW_JWT from the environment is used if left empty." : "Stored on the server with owner-only permissions."}>
              <input
                type="password"
                value={secrets.token}
                onChange={(event) => setSecrets({ ...secrets, token: event.target.value })}
                autoComplete="off"
                placeholder={secretsSet?.token ? "Saved. Type to replace." : "Not set"}
              />
            </Field>
          ) : null}
          <label className="inline-check">
            <input type="checkbox" checked={config.use_ssl} onChange={set("use_ssl")} /> Use TLS
          </label>
          {config.use_ssl ? (
            <label className="inline-check">
              <input type="checkbox" checked={config.verify_ssl} onChange={set("verify_ssl")} /> Verify the server certificate
            </label>
          ) : null}
        </>
      ) : (
        <Field label="Database" hint="Default database.">
          <PickOne label="Database" value={config.database} onPick={pick("database")} choices={schemas} placeholder="default" noun="database" optional />
        </Field>
      )}
      <AuthAdvice kind={kind} config={normalise(config, useConnection)} secretsSet={{ password: Boolean(secrets.password || secretsSet?.password), token: Boolean(secrets.token || secretsSet?.token) }} test={lastTest} />
      <Field group label="Schemas to read (optional)" hint={`Whose tables become available: tick them once listed, or type names separated by commas. Blank reads the default ${kind === "impala" ? "database" : "schema"}.`}>
        <PickMany value={config.schemas} onPick={pick("schemas")} choices={schemas} noun={noun} />
      </Field>
      <label className="inline-check">
        <input type="checkbox" checked={Boolean(config.do_as)} onChange={set("do_as")} /> Run queries as the signed-in user (do-as)
      </label>
      {config.do_as ? (
        <Field label="User name sent to the warehouse" hint="The warehouse must know this name. Use a short form if it knows people without their email domain.">
          <select value={config.do_as_name || "exact"} onChange={set("do_as_name")}>
            <option value="exact">As signed in</option>
            <option value="short">Without the @domain</option>
            <option value="short_lower">Without the @domain, lower case</option>
          </select>
        </Field>
      ) : null}
      <p className="muted small-note">
        {kind === "impala"
          ? "The account above signs in, and each query runs as the person or agent's user through Impala delegation (impala.doas.user). The account must be allowed to delegate."
          : "The account above signs in, and each query runs as the person or agent's user (X-Trino-User). Trino's impersonation rules must allow it."}{" "}
        Warehouse permissions then apply per user, whether they ask in the app, through the API or through MCP.
      </p>
      {visibility === "public" && !config.do_as ? (
        <p className="notice">
          This data source is public and do-as is off, so everyone who can use ChartFlow queries the warehouse with the account
          above. Turn on do-as to have the warehouse check each user instead.
        </p>
      ) : null}
      <div className="row">
        <button type="button" className="secondary" onClick={runTest} disabled={testing}>
          {testing ? "Testing…" : "Test connection"}
        </button>
        {test ? <Result result={test} /> : null}
      </div>
    </>
  )
}

const ADVICE_MARK = { warn: "Check", tip: "Tip", info: "Note" }

// Recommendations for the sign-in settings, refreshed as the form is edited: fixed rules a moment after each change, and
// the LLM once typing has paused. Only the non-secret settings are sent, with whether a password or token is entered.
function AuthAdvice({ kind, config, secretsSet, test }) {
  const [advice, setAdvice] = useState({ rules: [], llm: [], llm_enabled: false, llm_error: "" })
  const [asking, setAsking] = useState(false)
  const stamp = JSON.stringify([kind, config, secretsSet, test?.detail || "", test?.ok])
  useEffect(() => {
    if (!config.host && !config.data_connection) {
      setAdvice({ rules: [], llm: [], llm_enabled: false, llm_error: "" })
      return undefined
    }
    let stale = false
    const body = { kind, config, secrets_set: secretsSet, test: test ? { ok: test.ok, detail: test.detail } : null }
    const quick = setTimeout(() => {
      api.adviseSignIn({ ...body, llm: false }).then((found) => !stale && setAdvice((current) => ({ ...found, llm: current.llm }))).catch(() => {})
    }, 300)
    const slow = setTimeout(() => {
      setAsking(true)
      api
        .adviseSignIn({ ...body, llm: true })
        .then((found) => !stale && setAdvice(found))
        .catch(() => {})
        .finally(() => !stale && setAsking(false))
    }, 1600)
    return () => {
      stale = true
      clearTimeout(quick)
      clearTimeout(slow)
      setAsking(false)
    }
  }, [stamp])

  const items = [...advice.rules, ...advice.llm]
  if (!items.length && !asking && !advice.llm_error) return null
  return (
    <section className="advice" aria-label="Sign-in suggestions">
      <h3>
        Sign-in suggestions {asking ? <small className="muted" role="status">asking the LLM…</small> : null}
      </h3>
      {items.length ? (
        <ul aria-live="polite">
          {items.map((item) => (
            <li key={item.text} className={item.level}>
              {ADVICE_MARK[item.level] ? <b>{ADVICE_MARK[item.level]}</b> : null} {item.text}
            </li>
          ))}
        </ul>
      ) : null}
      {advice.llm_error ? <p className="muted tiny">{advice.llm_error}</p> : null}
      <p className="muted tiny">Suggestions, not checks against your server. Passwords and tokens are never sent to the LLM, only the non-secret settings above.</p>
    </section>
  )
}

export function normalise(config, useConnection) {
  const out = { ...config, port: Number(config.port) || 443 }
  if (!useConnection) out.data_connection = ""
  return out
}
