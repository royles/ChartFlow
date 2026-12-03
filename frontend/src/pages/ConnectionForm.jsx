import { useState } from "react"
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
})

export function adoptConfig(kind, config) {
  return { ...emptyConfig(kind), ...config, schemas: (config?.schemas || []).join(", ") }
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
  const set = (name) => (event) => {
    const value = event.target.type === "checkbox" ? event.target.checked : event.target.value
    setConfig((current) => ({ ...current, [name]: value }))
    setTest(null)
  }
  const auth = config.auth
  const password = auth === "ldap" || auth === "basic"
  const direct = !(kind === "impala" && useConnection)

  async function runTest() {
    setTesting(true)
    setTest(null)
    try {
      setTest(await api.testConnection({ id: sourceId, kind, config: normalise(config, useConnection), secrets }))
    } catch (err) {
      setTest({ ok: false, detail: err.message })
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
            <Field label="Host" hint={kind === "impala" ? "Coordinator host of the Impala virtual warehouse, without https://." : "Trino coordinator host, without https://."}>
              <input value={config.host} onChange={set("host")} placeholder="coordinator-abc.dw-env.example.cloudera.site" />
            </Field>
            <Field label="Port">
              <input type="number" min={1} max={65535} value={config.port} onChange={set("port")} />
            </Field>
          </div>
          {kind === "impala" ? (
            <div className="split">
              <Field label="HTTP path" hint="cliservice for a Cloudera virtual warehouse.">
                <input value={config.http_path} onChange={set("http_path")} placeholder="cliservice" />
              </Field>
              <Field label="Database" hint="Default database.">
                <input value={config.database} onChange={set("database")} placeholder="default" />
              </Field>
            </div>
          ) : (
            <div className="split">
              <Field label="Catalog">
                <input value={config.catalog} onChange={set("catalog")} placeholder="hive" />
              </Field>
              <Field label="Schema" hint="Optional default schema.">
                <input value={config.schema} onChange={set("schema")} placeholder="default" />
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
          <input value={config.database} onChange={set("database")} placeholder="default" />
        </Field>
      )}
      <Field label="Schemas to read (optional)" hint={`Comma-separated ${kind === "impala" ? "databases" : "schemas"} whose tables become available. Blank reads the default one.`}>
        <input value={config.schemas} onChange={set("schemas")} placeholder="sales, marketing" />
      </Field>
      <label className="inline-check">
        <input type="checkbox" checked={Boolean(config.do_as)} onChange={set("do_as")} /> Run queries as the signed-in user (do-as)
      </label>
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

export function normalise(config, useConnection) {
  const out = { ...config, port: Number(config.port) || 443 }
  if (!useConnection) out.data_connection = ""
  return out
}
