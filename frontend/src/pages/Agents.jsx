import { useEffect, useState } from "react"
import { api } from "../api"
import Peers from "../Peers"
import { Field } from "../components"

export default function Agents() {
  const [agent, setAgent] = useState(null)
  const [sources, setSources] = useState([])
  const [error, setError] = useState("")

  useEffect(() => {
    Promise.all([api.agent(), api.listSources()])
      .then(([next, list]) => {
        setAgent(next)
        setSources(list.data_sources)
      })
      .catch((err) => setError(err.message))
  }, [])

  const url = agent ? `${window.location.origin}${agent.mcp_path}` : ""

  return (
    <main className="workspace narrow">
      <div className="section-head">
        <h1>Agents</h1>
        <p>
          Any MCP client can read your warehouse and draw charts through the same tools. An external LLM does the planning, so
          no model has to be set here. Try the tools below first, then connect a client.
        </p>
      </div>
      {error ? <p className="banner">{error}</p> : null}
      {agent ? (
        <>
          <section className="panel">
            <h2>Connect a client</h2>
            <p>
              Endpoint <code>{agent.mcp_path}</code> on this application’s URL ({agent.transport}).
            </p>
            <pre className="snippet-code">{`{
  "mcpServers": {
    "chartflow": { "url": "${url}" }
  }
}`}</pre>
            <p className="hint">Or from a terminal:</p>
            <pre className="snippet-code">{`claude mcp add --transport http chartflow ${url}`}</pre>
            <p className="hint">
              Every MCP request carries a user. Clients that support MCP sign-in (OAuth) open a
              sign-in page the first time they connect; others send a token from the <a href="#/access">Access</a> page as{" "}
              <code>Authorization: Bearer …</code>. Tools then run as that user, and data sources set to do-as pass the user to
              the warehouse. The Playground below runs as you.
            </p>
            <p className="hint">
              On Cloudera AI, set the application to allow unauthenticated access so external agents can reach it; ChartFlow then
              does the sign-in itself. If the host name is rejected, add it under Allowed MCP hosts on the Advanced page.
            </p>
          </section>
          <Playground agent={agent} sources={sources} />
          <section className="panel">
            <h2>Tools</h2>
            <ul className="tools">
              {agent.tools.map((tool) => (
                <li key={tool.name}>
                  <code>{tool.name}</code>
                  <span>{tool.description}</span>
                </li>
              ))}
            </ul>
          </section>
        </>
      ) : null}
      <Peers />
    </main>
  )
}

function Playground({ agent, sources }) {
  const [name, setName] = useState("list_data_sources")
  const [values, setValues] = useState({})
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")
  const [reply, setReply] = useState(null)
  const tool = agent.tools.find((item) => item.name === name)

  useEffect(() => {
    const defaults = {}
    for (const param of tool.params) {
      if (param.name === "data_source") defaults.data_source = sources[0]?.id || ""
      else if (param.default !== undefined) defaults[param.name] = String(param.default)
    }
    setValues(defaults)
    setReply(null)
    setError("")
  }, [name, sources.length])

  async function run(event) {
    event.preventDefault()
    setBusy(true)
    setError("")
    setReply(null)
    try {
      setReply(await api.callTool(name, values))
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  const image = reply?.content.find((item) => item.type === "image")
  return (
    <form className="panel" onSubmit={run}>
      <h2>Try a tool</h2>
      <p className="hint">Runs the same function an MCP client would call, as the “mcp” source in the audit log.</p>
      <Field label="Tool">
        <select value={name} onChange={(event) => setName(event.target.value)}>
          {agent.tools.map((item) => (
            <option key={item.name} value={item.name}>
              {item.name}
            </option>
          ))}
        </select>
      </Field>
      <p className="hint">{tool.description}</p>
      {tool.params.map((param) => (
        <Field key={param.name} label={`${param.name}${param.required ? " *" : ""}`} hint={param.help}>
          {param.name === "data_source" ? (
            <select value={values.data_source || ""} onChange={(event) => setValues({ ...values, data_source: event.target.value })}>
              {sources.map((source) => (
                <option key={source.id} value={source.id}>
                  {source.name}
                </option>
              ))}
            </select>
          ) : param.type === "text" ? (
            <textarea rows={4} value={values[param.name] || ""} onChange={(event) => setValues({ ...values, [param.name]: event.target.value })} spellCheck={false} />
          ) : (
            <input value={values[param.name] || ""} onChange={(event) => setValues({ ...values, [param.name]: event.target.value })} />
          )}
        </Field>
      ))}
      <button type="submit" disabled={busy}>
        {busy ? "Running…" : "Run"}
      </button>
      {error ? <p className="banner spaced">{error}</p> : null}
      {reply ? (
        <div className="reply-out">
          {image ? <img className="tool-image" alt="The chart returned by the tool" src={`data:${image.mimeType};base64,${image.data}`} /> : null}
          <pre className="snippet-code out">{JSON.stringify(reply.data, null, 2)}</pre>
        </div>
      ) : null}
    </form>
  )
}
