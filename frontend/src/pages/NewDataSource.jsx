import { useEffect, useState } from "react"
import { api } from "../api"
import { Field, Sharing } from "../components"
import ConnectionForm, { emptyConfig, normalise } from "./ConnectionForm"

export default function NewDataSource({ welcome, auth, admin, onChange }) {
  const [kind, setKind] = useState("impala")
  const [name, setName] = useState("")
  const [description, setDescription] = useState("")
  const [config, setConfig] = useState(emptyConfig("impala"))
  const [secrets, setSecrets] = useState({ password: "", token: "" })
  const [visibility, setVisibility] = useState(auth === false ? "public" : "private")
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")

  useEffect(() => setConfig(emptyConfig(kind)), [kind])

  async function onSubmit(event) {
    event.preventDefault()
    setBusy(true)
    setError("")
    try {
      const created = await api.createSource({
        name,
        description,
        kind,
        config: normalise(config, Boolean(config.data_connection)),
        secrets,
        visibility,
      })
      await onChange?.()
      window.location.hash = `#/ds/${created.id}/manage`
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <form className="workspace narrow" onSubmit={onSubmit}>
      <div className="section-head">
        <h1>{welcome ? "Connect a data warehouse" : "New data source"}</h1>
        <p>
          Connect Cloudera Data Warehouse (Impala), or Trino. Use a read-only account: ChartFlow only runs single SELECT
          statements, but the account is the real safeguard.
        </p>
      </div>
      {error ? <p className="banner">{error}</p> : null}
      <section className="panel">
        <Field label="Warehouse">
          <select value={kind} onChange={(event) => setKind(event.target.value)}>
            <option value="impala">Cloudera Data Warehouse: Impala</option>
            <option value="trino">Trino</option>
          </select>
        </Field>
        <Field label="Name" hint="Shown in the sidebar.">
          <input value={name} onChange={(event) => setName(event.target.value)} maxLength={80} required placeholder="Sales warehouse" />
        </Field>
        <Field label="Description (optional)" hint="Helps people and agents know what is in it.">
          <input value={description} onChange={(event) => setDescription(event.target.value)} maxLength={500} />
        </Field>
        {auth ? <Sharing noun="data source" value={visibility} onChange={setVisibility} /> : null}
      </section>
      <section className="panel">
        <h2>Connection</h2>
        <ConnectionForm
          kind={kind}
          config={config}
          setConfig={setConfig}
          secrets={secrets}
          setSecrets={setSecrets}
          clear={[]}
          setClear={() => {}}
          appCredentials={admin}
          visibility={visibility}
        />
      </section>
      <div className="row">
        <button type="submit" disabled={busy || !name.trim()}>
          {busy ? "Creating…" : "Create data source"}
        </button>
        {welcome ? <a href="#/">Use the sample instead</a> : null}
      </div>
    </form>
  )
}
