import { useCallback, useEffect, useState } from "react"
import { api, setCsrf } from "./api"
import { Icon } from "./components"
import Access from "./pages/Access"
import Advanced from "./pages/Advanced"
import Agents from "./pages/Agents"
import Chat from "./pages/Chat"
import { Dashboard, DashboardList } from "./pages/Dashboards"
import Login from "./pages/Login"
import Manage from "./pages/Manage"
import Models from "./pages/Models"
import NewDataSource from "./pages/NewDataSource"
import Quality from "./pages/Quality"

function readRoute() {
  const hash = (window.location.hash.replace(/^#/, "") || "/").split("?")[0]
  const manage = hash.match(/^\/ds\/([^/]+)\/manage$/)
  if (manage) return { name: "manage", id: decodeURIComponent(manage[1]) }
  const board = hash.match(/^\/dashboards\/([^/]+)$/)
  if (board) return { name: "dashboard", id: decodeURIComponent(board[1]) }
  if (hash === "/dashboards") return { name: "dashboards" }
  const chat = hash.match(/^\/ds\/([^/]+)$/)
  if (chat) return { name: "chat", id: decodeURIComponent(chat[1]) }
  for (const name of ["new", "models", "agents", "quality", "advanced", "access"]) if (hash === `/${name}`) return { name }
  return { name: "home" }
}

export default function App() {
  const [session, setSession] = useState(null)

  const adopt = useCallback((reply) => {
    setCsrf(reply?.csrf)
    setSession(reply)
  }, [])

  useEffect(() => {
    api
      .session()
      .then(adopt)
      .catch(() => adopt({ auth: true, user: null }))
    const signedOut = () => adopt({ auth: true, user: null })
    window.addEventListener("chartflow:signed-out", signedOut)
    return () => window.removeEventListener("chartflow:signed-out", signedOut)
  }, [adopt])

  if (session === null) return null
  if (session.auth && !session.user) return <Login onSignedIn={adopt} />
  return <Workspace user={session.user} auth={session.auth} onSignOut={() => api.logout().finally(() => adopt({ auth: true, user: null }))} />
}

function Workspace({ user, auth, onSignOut }) {
  const [route, setRoute] = useState(readRoute)
  const [sources, setSources] = useState([])
  const [loaded, setLoaded] = useState(false)
  const admin = user.roles.includes("admin")
  const real = sources.filter((item) => !item.scratchpad)
  const scratchpad = sources.find((item) => item.scratchpad)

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
    if (route.name !== "home" || !loaded || real.length === 0) return
    const last = localStorage.getItem("chartflow:last-source")
    const target = real.find((item) => item.id === last) || real[0]
    window.location.replace(`#/ds/${target.id}`)
  }, [route, loaded, sources])

  const active = route.name === "chat" || route.name === "manage" ? route.id : null
  const foot = [
    admin ? ["quality", "gauge", "Quality"] : null,
    admin ? ["models", "cpu", "Models"] : null,
    admin ? ["advanced", "sliders", "Advanced"] : null,
    ["agents", "plug", "Agents (MCP)"],
    ["access", "gear", "Access"],
  ].filter(Boolean)

  return (
    <div className="app">
      <aside className="sidebar">
        <a className="brand" href="#/">
          <img className="logo" src="favicon.svg" alt="" />
          ChartFlow
        </a>
        <a className="button new" href="#/new">
          <Icon name="plus" /> New data source
        </a>
        <nav className="kb-list top" aria-label="Dashboards">
          <a href="#/dashboards" aria-current={route.name === "dashboards" || route.name === "dashboard" ? "page" : undefined}>
            <Icon name="layout" size={15} />
            <span>Dashboards</span>
          </a>
        </nav>
        <p className="label">Data sources</p>
        <nav className="kb-list" aria-label="Data sources">
          {real.map((item) => (
            <a key={item.id} href={`#/ds/${item.id}`} aria-current={item.id === active ? "page" : undefined} title={auth ? `${item.visibility === "public" ? "Public" : "Private"}, owned by ${item.owner}` : undefined}>
              <Icon name="database" size={15} />
              <span>{item.name}</span>
              {item.visibility === "public" ? (
                <span className="shared" title={`Public, owned by ${item.owner}`}>
                  <Icon name="globe" size={12} />
                </span>
              ) : null}
              <small>{item.dialect}</small>
            </a>
          ))}
          {loaded && real.length === 0 ? <p className="muted small-note">None yet</p> : null}
          {scratchpad ? (
            <a className="scratchpad" href={`#/ds/${scratchpad.id}`} aria-current={scratchpad.id === active ? "page" : undefined} title={scratchpad.description}>
              <Icon name="table" size={15} />
              <span>{scratchpad.name}</span>
              <small>temporary</small>
            </a>
          ) : null}
        </nav>
        <nav className="foot" aria-label="Settings">
          {foot.map(([key, icon, label]) => (
            <a key={key} href={`#/${key}`} aria-current={route.name === key ? "page" : undefined}>
              <Icon name={icon} size={15} />
              <span>{label}</span>
            </a>
          ))}
          {auth ? (
            <button type="button" className="signout" onClick={onSignOut} title="Sign out">
              <span>{user.username}</span>
              <small>Sign out</small>
            </button>
          ) : null}
        </nav>
      </aside>
      <div className="stage">
        {route.name === "chat" ? <Chat key={route.id} id={route.id} /> : null}
        {route.name === "dashboards" ? (
          <div className="page">
            <DashboardList />
          </div>
        ) : null}
        {route.name === "dashboard" ? <Dashboard key={route.id} id={route.id} /> : null}
        {route.name === "manage" ? (
          <div className="page">
            <Manage key={route.id} id={route.id} user={user} admin={admin} onChange={refresh} />
          </div>
        ) : null}
        {route.name === "new" ? (
          <div className="page">
            <NewDataSource auth={auth} admin={admin} onChange={refresh} />
          </div>
        ) : null}
        {route.name === "models" && admin ? (
          <div className="page">
            <Models />
          </div>
        ) : null}
        {route.name === "quality" && admin ? (
          <div className="page">
            <Quality sources={real} />
          </div>
        ) : null}
        {route.name === "advanced" && admin ? (
          <div className="page">
            <Advanced user={user} auth={auth} />
          </div>
        ) : null}
        {route.name === "agents" ? (
          <div className="page">
            <Agents />
          </div>
        ) : null}
        {route.name === "access" ? (
          <div className="page">
            <Access user={user} />
          </div>
        ) : null}
        {route.name === "home" && loaded && real.length === 0 ? (
          <div className="page">
            <NewDataSource welcome auth={auth} admin={admin} onChange={refresh} />
          </div>
        ) : null}
      </div>
    </div>
  )
}
