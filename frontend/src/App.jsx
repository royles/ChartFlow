import { useCallback, useEffect, useState } from "react"
import { api } from "./api"
import { Icon } from "./components"
import Advanced from "./pages/Advanced"
import Agents from "./pages/Agents"
import Chat from "./pages/Chat"
import Manage from "./pages/Manage"
import Models from "./pages/Models"
import NewDataSource from "./pages/NewDataSource"
import Quality from "./pages/Quality"

function readRoute() {
  const hash = (window.location.hash.replace(/^#/, "") || "/").split("?")[0]
  const manage = hash.match(/^\/ds\/([^/]+)\/manage$/)
  if (manage) return { name: "manage", id: decodeURIComponent(manage[1]) }
  const chat = hash.match(/^\/ds\/([^/]+)$/)
  if (chat) return { name: "chat", id: decodeURIComponent(chat[1]) }
  for (const name of ["new", "models", "agents", "quality", "advanced"]) if (hash === `/${name}`) return { name }
  return { name: "home" }
}

export default function App() {
  const [route, setRoute] = useState(readRoute)
  const [sources, setSources] = useState([])
  const [loaded, setLoaded] = useState(false)

  const refresh = useCallback(
    () =>
      api
        .listSources()
        .then((result) => setSources(result.data_sources))
        .catch(() => {})
        .finally(() => setLoaded(true)),
    [],
  )

  useEffect(() => {
    refresh()
    const onChange = () => setRoute(readRoute())
    window.addEventListener("hashchange", onChange)
    return () => window.removeEventListener("hashchange", onChange)
  }, [refresh])

  useEffect(() => {
    if (route.name !== "home" || !loaded || sources.length === 0) return
    const last = localStorage.getItem("chartflow:last-source")
    const target = sources.find((item) => item.id === last) || sources[0]
    window.location.replace(`#/ds/${target.id}`)
  }, [route, loaded, sources])

  const active = route.name === "chat" || route.name === "manage" ? route.id : null
  const foot = [
    ["quality", "gauge", "Quality"],
    ["models", "cpu", "Models"],
    ["advanced", "sliders", "Advanced"],
    ["agents", "plug", "Agents (MCP)"],
  ]

  return (
    <div className="app">
      <aside className="sidebar">
        <a className="brand" href="#/">
          <span className="logo" aria-hidden="true" />
          ChartFlow
        </a>
        <a className="button new" href="#/new">
          <Icon name="plus" /> New data source
        </a>
        <p className="label">Data sources</p>
        <nav className="kb-list" aria-label="Data sources">
          {sources.map((item) => (
            <a key={item.id} href={`#/ds/${item.id}`} aria-current={item.id === active ? "page" : undefined}>
              <Icon name="database" size={15} />
              <span>{item.name}</span>
              <small>{item.dialect}</small>
            </a>
          ))}
          {loaded && sources.length === 0 ? <p className="muted small-note">None yet</p> : null}
        </nav>
        <nav className="foot" aria-label="Settings">
          {foot.map(([key, icon, label]) => (
            <a key={key} href={`#/${key}`} aria-current={route.name === key ? "page" : undefined}>
              <Icon name={icon} size={15} />
              <span>{label}</span>
            </a>
          ))}
        </nav>
      </aside>
      <div className="stage">
        {route.name === "chat" ? <Chat key={route.id} id={route.id} /> : null}
        {route.name === "manage" ? (
          <div className="page">
            <Manage key={route.id} id={route.id} onChange={refresh} />
          </div>
        ) : null}
        {route.name === "new" ? (
          <div className="page">
            <NewDataSource onChange={refresh} />
          </div>
        ) : null}
        {route.name === "models" ? (
          <div className="page">
            <Models />
          </div>
        ) : null}
        {route.name === "quality" ? (
          <div className="page">
            <Quality sources={sources} />
          </div>
        ) : null}
        {route.name === "advanced" ? (
          <div className="page">
            <Advanced />
          </div>
        ) : null}
        {route.name === "agents" ? (
          <div className="page">
            <Agents />
          </div>
        ) : null}
        {route.name === "home" && loaded && sources.length === 0 ? (
          <div className="page">
            <NewDataSource welcome onChange={refresh} />
          </div>
        ) : null}
      </div>
    </div>
  )
}
