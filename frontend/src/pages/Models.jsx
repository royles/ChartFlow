import { useEffect, useState } from "react"
import { api } from "../api"
import { Field } from "../components"

const ROLES = [
  {
    id: "llm",
    title: "LLM",
    providers: [
      ["none", "None"],
      ["bedrock", "Amazon Bedrock"],
      ["openai", "OpenAI client API"],
    ],
    blurb:
      "Plans the query, looks at the data, and explains the chart. With none, the chat points to the right tables and you use the chart builder. External agents can still use the MCP tools.",
  },
  {
    id: "judge",
    title: "Judge model (optional)",
    providers: [
      ["same", "Same as the LLM"],
      ["none", "None"],
      ["bedrock", "Amazon Bedrock"],
      ["openai", "OpenAI client API"],
    ],
    blurb:
      "Reviews every answer in the background: does the SQL answer the question, and is the chart suitable, honest and readable. Use a different model for an independent check. Accessibility checks always run without a model.",
  },
]

const SUGGESTIONS = {
  bedrock: [
    "anthropic.claude-sonnet-4-5-20250929-v1:0",
    "us.anthropic.claude-sonnet-4-20250514-v1:0",
    "us.anthropic.claude-3-7-sonnet-20250219-v1:0",
    "us.anthropic.claude-3-5-haiku-20241022-v1:0",
    "amazon.nova-pro-v1:0",
  ],
  openai: ["gpt-4.1", "gpt-4.1-mini", "gpt-4o", "gpt-4o-mini"],
}

const EMPTY_SECRETS = { access_key_id: "", secret_access_key: "", session_token: "", api_key: "" }

export default function Models() {
  const [saved, setSaved] = useState(null)
  const [draft, setDraft] = useState(null)
  const [secrets, setSecrets] = useState(EMPTY_SECRETS)
  const [clear, setClear] = useState([])
  const [results, setResults] = useState({})
  const [testing, setTesting] = useState("")
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")
  const [notice, setNotice] = useState("")

  function adopt(next) {
    setSaved(next)
    setDraft({ region: next.bedrock.region, base_url: next.openai.base_url, llm: { ...next.llm }, judge: { ...next.judge } })
    setSecrets(EMPTY_SECRETS)
    setClear([])
  }

  useEffect(() => {
    api
      .getModels()
      .then(adopt)
      .catch((err) => setError(err.message))
  }, [])

  function payload() {
    const bedrock = { region: draft.region }
    for (const key of ["access_key_id", "secret_access_key", "session_token"]) bedrock[key] = secrets[key]
    return { bedrock, openai: { base_url: draft.base_url, api_key: secrets.api_key }, llm: draft.llm, judge: draft.judge, clear }
  }

  const setCredential = (event) => setSecrets((current) => ({ ...current, [event.target.name]: event.target.value }))
  const toggleClear = (name) => setClear((current) => (current.includes(name) ? current.filter((item) => item !== name) : [...current, name]))

  function setRole(role, changes) {
    setDraft((current) => ({ ...current, [role]: { ...current[role], ...changes } }))
    setResults((current) => ({ ...current, [role]: undefined }))
  }

  async function testRole(role) {
    setTesting(role)
    try {
      const result = await api.testModel(role, payload())
      setResults((current) => ({ ...current, [role]: result }))
    } catch (err) {
      setResults((current) => ({ ...current, [role]: { ok: false, detail: err.message } }))
    } finally {
      setTesting("")
    }
  }

  async function onSave(event) {
    event.preventDefault()
    setBusy(true)
    setError("")
    setNotice("")
    try {
      adopt(await api.saveModels(payload()))
      setNotice("Saved. Model changes apply to the next question.")
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  if (!saved || !draft) return <main className="workspace">{error ? <p className="banner">{error}</p> : <p className="muted">Loading…</p>}</main>

  return (
    <form className="workspace models" onSubmit={onSave}>
      <div className="section-head">
        <h1>Models</h1>
        <p>Credentials and the models ChartFlow uses. Secrets are stored on the server and never shown again.</p>
      </div>
      {error ? <p className="banner">{error}</p> : null}
      {notice ? <p className="notice">{notice}</p> : null}

      <div className="columns even">
        <section className="panel">
          <h2>AWS Bedrock</h2>
          <Field label="Default region" hint={`Blank uses ${saved.bedrock.effective_region} from the environment or the default.`}>
            <input value={draft.region} onChange={(event) => setDraft({ ...draft, region: event.target.value })} placeholder={saved.bedrock.effective_region} />
          </Field>
          {[
            ["access_key_id", "Access key id"],
            ["secret_access_key", "Secret access key"],
            ["session_token", "Session token"],
          ].map(([name, label]) => (
            <Secret key={name} label={label} name={name} isSet={saved.bedrock[`${name}_set`]} value={secrets[name]} onChange={setCredential} cleared={clear.includes(`bedrock.${name}`)} onClear={() => toggleClear(`bedrock.${name}`)} />
          ))}
          <p className="hint">
            {saved.bedrock.credential_source === "saved" ? "Using the saved keys." : "No keys saved: the Cloudera AI runtime role or AWS environment credentials are used."}
          </p>
        </section>

        <section className="panel">
          <h2>OpenAI client API</h2>
          <Field
            label="Default base URL"
            hint={
              saved.openai.effective_base_url && !draft.base_url
                ? `Blank uses ${saved.openai.effective_base_url} from the environment.`
                : "Blank means https://api.openai.com/v1. Works with any server that speaks this API, such as Cloudera AI Inference."
            }
          >
            <input value={draft.base_url} onChange={(event) => setDraft({ ...draft, base_url: event.target.value })} placeholder="https://api.openai.com/v1" />
          </Field>
          <Secret label="API key" name="api_key" isSet={saved.openai.api_key_set} value={secrets.api_key} onChange={setCredential} cleared={clear.includes("openai.api_key")} onClear={() => toggleClear("openai.api_key")} />
          <p className="hint">
            {saved.openai.api_key_source === "saved" && "Using the saved key."}
            {saved.openai.api_key_source === "environment" && "No key saved: OPENAI_API_KEY from the environment is used."}
            {saved.openai.api_key_source === "none" && "No key yet. A server that needs none can be used with just a base URL."}
          </p>
        </section>
      </div>

      <div className="roles">
        {ROLES.map((role) => (
          <RoleCard
            key={role.id}
            role={role}
            value={draft[role.id]}
            fallbackRegion={draft.region || saved.bedrock.effective_region}
            fallbackUrl={draft.base_url || saved.openai.effective_base_url || "https://api.openai.com/v1"}
            result={results[role.id]}
            testing={testing === role.id}
            onChange={(changes) => setRole(role.id, changes)}
            onTest={() => testRole(role.id)}
          />
        ))}
      </div>

      <section className="panel">
        <div className="row">
          <button type="submit" disabled={busy}>
            {busy ? "Saving…" : "Save settings"}
          </button>
          <button
            type="button"
            className="secondary"
            disabled={Boolean(testing)}
            onClick={async () => {
              for (const role of ROLES) await testRole(role.id)
            }}
          >
            {testing ? "Testing…" : "Test all"}
          </button>
        </div>
        <p className="hint">Tests send one small real request using what is on this page, saved or not. A key left blank keeps the saved one.</p>
      </section>
    </form>
  )
}

function Secret({ label, name, isSet, value, onChange, cleared, onClear }) {
  return (
    <Field label={label}>
      <input type="password" name={name} value={value} onChange={onChange} autoComplete="off" placeholder={isSet ? "Saved. Type to replace." : "Not set"} disabled={cleared} />
      {isSet ? (
        <span className="inline">
          <input type="checkbox" checked={cleared} onChange={onClear} /> Remove the saved value on save
        </span>
      ) : null}
    </Field>
  )
}

function RoleCard({ role, value, fallbackRegion, fallbackUrl, result, testing, onChange, onTest }) {
  const fixed = ["none", "same"].includes(value.provider)
  const listId = `models-${role.id}`
  return (
    <section className="panel role">
      <h2>{role.title}</h2>
      <p className="hint">{role.blurb}</p>
      <div className="split">
        <Field label="Provider">
          <select value={value.provider} onChange={(event) => onChange({ provider: event.target.value, model: SUGGESTIONS[event.target.value]?.[0] || "" })}>
            {role.providers.map(([id, label]) => (
              <option key={id} value={id}>
                {label}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Model id" hint={fixed ? "Nothing to set." : "Pick a suggestion or type any model id."}>
          <input value={value.model} onChange={(event) => onChange({ model: event.target.value })} list={listId} disabled={fixed} placeholder={fixed ? "" : "Model id"} />
          <datalist id={listId}>
            {(SUGGESTIONS[value.provider] || []).map((model) => (
              <option key={model} value={model} />
            ))}
          </datalist>
        </Field>
      </div>
      {value.provider === "bedrock" ? (
        <Field label="AWS region" hint={value.region ? "This model is called in this region." : `Blank uses the Bedrock region above: ${fallbackRegion}.`}>
          <input value={value.region || ""} onChange={(event) => onChange({ region: event.target.value })} placeholder={fallbackRegion} />
        </Field>
      ) : null}
      {value.provider === "openai" ? (
        <Field label="Base URL" hint={value.base_url ? "This model is called at this address." : `Blank uses the default base URL: ${fallbackUrl}`}>
          <input value={value.base_url || ""} onChange={(event) => onChange({ base_url: event.target.value })} placeholder={fallbackUrl} />
        </Field>
      ) : null}
      <div className="row">
        <button type="button" className="secondary" onClick={onTest} disabled={testing}>
          {testing ? "Testing…" : "Test"}
        </button>
        {result ? <Result result={result} /> : null}
      </div>
    </section>
  )
}

function Result({ result }) {
  const status = result.skipped ? "skip" : result.ok ? "ok" : "fail"
  const label = result.skipped ? "Nothing to test" : result.ok ? "Works" : "Failed"
  return (
    <p className={`result ${status}`} role="status">
      <strong>{label}</strong>
      {result.latency_ms ? ` · ${result.latency_ms} ms` : ""} · {result.detail}
    </p>
  )
}
