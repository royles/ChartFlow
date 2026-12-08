import { useEffect, useRef, useState } from "react"
import { Icon } from "../components"

const LAYER_NAMES = { bronze: "Bronze", silver: "Silver", gold: "Gold" }
const LAYER_HELP = {
  bronze: "Bronze: raw data as it arrived",
  silver: "Silver: cleaned and conformed",
  gold: "Gold: modelled for reporting",
}
const ROLE_NAMES = { fact: "Fact", dimension: "Dimension" }
const FIRST_COLUMNS = 10

export function LayerBadge({ layer, confidence, chosen }) {
  if (!layer) return null
  const how = chosen ? "set by you" : confidence ? `${confidence} confidence` : ""
  return (
    <span className={`layer-badge ${layer}`} title={`${LAYER_HELP[layer]}${how ? ` (${how})` : ""}`}>
      <i aria-hidden="true">{layer[0].toUpperCase()}</i>
      {LAYER_NAMES[layer]}
      {!chosen && confidence === "low" ? <small> (likely)</small> : null}
    </span>
  )
}

function strength(value) {
  return value >= 0.8 ? "Strong" : value >= 0.6 ? "Likely" : "Possible"
}

// Every table is a card with its columns. Columns that look like keys or links to another table say so, and the link
// takes you to the other table's card. The layer (bronze, silver, gold) and role (fact, dimension) are inferred from
// the schema and kept with the data source; the reasons are one click away.
export default function TableCards({ tables, schema, editable, onToggle, onDescribe, onLayer, renderDetail }) {
  const [open, setOpen] = useState(null)
  const [all, setAll] = useState({})
  const [flash, setFlash] = useState("")
  const [byLayer, setByLayer] = useState(true)
  const timer = useRef(null)
  useEffect(() => () => clearTimeout(timer.current), [])

  const info = schema?.tables || {}
  const links = (schema?.relationships || []).filter((link) => link.status !== "rejected")
  const layered = tables.some((table) => info[table.id]?.layer)

  function go(tableId, column) {
    const target = document.getElementById(column ? `col-${tableId}-${column}` : `table-${tableId}`)
    if (!target) return
    if (column) setAll((current) => ({ ...current, [tableId]: true }))
    requestAnimationFrame(() => {
      const node = document.getElementById(column ? `col-${tableId}-${column}` : `table-${tableId}`)
      node?.scrollIntoView({ block: "center" })
      node?.focus({ preventScroll: true })
    })
    setFlash(column ? `${tableId}.${column}` : tableId)
    clearTimeout(timer.current)
    timer.current = setTimeout(() => setFlash(""), 1800)
  }

  const groups = byLayer && layered
    ? [...["bronze", "silver", "gold"].map((layer) => [layer, tables.filter((table) => info[table.id]?.layer === layer)]), ["", tables.filter((table) => !info[table.id]?.layer)]].filter(([, items]) => items.length)
    : [["", tables]]

  const card = (table) => {
    const entry = info[table.id] || {}
    const out = links.filter((link) => link.from_id === table.id)
    const into = links.filter((link) => link.to_id === table.id)
    const outByColumn = new Map()
    for (const link of out) outByColumn.set(link.from_column, [...(outByColumn.get(link.from_column) || []), link])
    const columns = all[table.id] || open === table.id ? table.columns : table.columns.slice(0, FIRST_COLUMNS)
    const related = [...new Map([...out.map((link) => [link.to_id, link.to]), ...into.map((link) => [link.from_id, link.from])]).entries()]
    const headingId = `heading-${table.id}`
    return (
      <li key={table.id} id={`table-${table.id}`} tabIndex={-1} className={`table-card${table.included ? "" : " off"}${flash === table.id ? " flash" : ""}`} aria-labelledby={headingId}>
        <header>
          <input type="checkbox" checked={table.included} onChange={() => onToggle(table)} disabled={!editable} aria-label={`Use ${table.schema}.${table.table}`} />
          <h3 id={headingId}>
            {table.schema}.<strong>{table.table}</strong>
          </h3>
          <span className="badges">
            <LayerBadge layer={entry.layer} confidence={entry.confidence} chosen={entry.layer_set && entry.layer_set !== "auto"} />
            {entry.role ? (
              <span className={`role-badge ${entry.role}`} title={(entry.role_reasons || [])[0] || ""}>
                {ROLE_NAMES[entry.role]}
              </span>
            ) : null}
          </span>
        </header>
        <input
          className="desc"
          defaultValue={table.description}
          aria-label={`Description of ${table.table}`}
          placeholder={editable ? "What is in this table?" : ""}
          readOnly={!editable}
          maxLength={500}
          onBlur={(event) => onDescribe(table, event.target.value)}
        />
        {related.length ? (
          <p className="related">
            <span className="muted tiny">Linked to</span>
            {related.map(([id, name]) => (
              <button key={id} type="button" className="chip small" onClick={() => go(id)}>
                {name}
              </button>
            ))}
          </p>
        ) : null}
        {entry.sources?.length ? (
          <p className="related">
            <span className="muted tiny">Built from</span>
            {entry.sources.map((name) => {
              const source = tables.find((item) => `${item.schema}.${item.table}` === name)
              return source ? (
                <button key={name} type="button" className="chip small" onClick={() => go(source.id)}>
                  {name}
                </button>
              ) : null
            })}
          </p>
        ) : null}
        <ul className="col-list" aria-label={`Columns of ${table.table}`}>
          {columns.map((column) => {
            const key = entry.key_column === column.name
            const to = outByColumn.get(column.name) || []
            const used = into.filter((link) => link.to_column === column.name)
            return (
              <li key={column.name} id={`col-${table.id}-${column.name}`} tabIndex={-1} className={flash === `${table.id}.${column.name}` ? "flash" : ""}>
                <span className="col-name">{column.name}</span>
                <small className="col-type">{column.type}</small>
                {key ? (
                  <span className="key-badge" title={`${column.name} looks like this table's key`}>
                    Key
                  </span>
                ) : null}
                {to.map((link) => (
                  <button key={link.id} type="button" className="link-badge" title={`${strength(link.confidence)} link: ${link.reasons[0] || ""}`} onClick={() => go(link.to_id, link.to_column)}>
                    <Icon name="chevronRight" size={12} /> {link.to.split(".").pop()}.{link.to_column}
                  </button>
                ))}
                {used.length ? (
                  <span className="muted tiny" title={used.map((link) => `${link.from}.${link.from_column}`).join(", ")}>
                    used by {used.length}
                  </span>
                ) : null}
              </li>
            )
          })}
        </ul>
        {table.columns.length > FIRST_COLUMNS && open !== table.id ? (
          <button type="button" className="ghost small" onClick={() => setAll((current) => ({ ...current, [table.id]: !current[table.id] }))} aria-expanded={Boolean(all[table.id])}>
            {all[table.id] ? "Show fewer columns" : `Show all ${table.columns.length} columns`}
          </button>
        ) : null}
        <footer>
          {entry.layer || entry.role ? (
            <details className="why">
              <summary>Why {entry.layer ? `${LAYER_NAMES[entry.layer].toLowerCase()}` : entry.role}?</summary>
              <ul>
                {(entry.layer_set && entry.layer_set !== "auto" ? [`Set by you${entry.inferred_layer ? `; the schema suggests ${entry.inferred_layer}` : ""}.`] : entry.reasons || []).map((reason) => (
                  <li key={reason}>{reason}</li>
                ))}
                {(entry.role_reasons || []).map((reason) => (
                  <li key={reason}>{`${ROLE_NAMES[entry.role]}: ${reason}`}</li>
                ))}
              </ul>
            </details>
          ) : (
            <span className="muted tiny">No layer signals in the names or columns.</span>
          )}
          {editable ? (
            <label className="layer-pick">
              <span className="muted tiny">Layer</span>
              <select value={entry.layer_set || "auto"} onChange={(event) => onLayer(table, event.target.value)}>
                <option value="auto">Inferred{entry.inferred_layer ? ` (${LAYER_NAMES[entry.inferred_layer]})` : " (none)"}</option>
                <option value="bronze">Bronze</option>
                <option value="silver">Silver</option>
                <option value="gold">Gold</option>
                <option value="none">None</option>
              </select>
            </label>
          ) : null}
          <button type="button" className="secondary small" onClick={() => setOpen(open === table.id ? null : table.id)} aria-expanded={open === table.id}>
            <Icon name="table" size={13} /> {open === table.id ? "Hide data" : "Explore data"}
          </button>
        </footer>
        {open === table.id ? renderDetail(table) : null}
      </li>
    )
  }

  return (
    <>
      {layered ? (
        <label className="inline-check group-toggle">
          <input type="checkbox" checked={byLayer} onChange={(event) => setByLayer(event.target.checked)} /> Group by layer
        </label>
      ) : null}
      {groups.map(([layer, items]) => (
        <section key={layer || "other"} className={`layer-group ${layer}`} aria-label={layer ? `${LAYER_NAMES[layer]} tables` : "Tables"}>
          {layer || groups.length > 1 ? (
            <h3 className="layer-title">
              {layer ? <LayerBadge layer={layer} chosen /> : "No layer found"} <small className="muted">{items.length} {items.length === 1 ? "table" : "tables"}</small>
            </h3>
          ) : null}
          <ul className="card-grid">{items.map(card)}</ul>
        </section>
      ))}
    </>
  )
}

// The summary, and the list of links with a way to confirm or reject each.
export function SchemaInsights({ schema, tables, editable, onInfer, onLink, busy }) {
  if (!schema) return null
  const { summary } = schema
  const all = schema.relationships
  const live = all.filter((link) => link.status !== "rejected")
  const rejected = all.filter((link) => link.status === "rejected")
  const name = (id) => tables.find((table) => table.id === id)
  const parts = [
    `${summary.links} ${summary.links === 1 ? "link" : "links"} between tables${summary.confirmed ? ` (${summary.confirmed} confirmed)` : ""}`,
    ...["bronze", "silver", "gold"].filter((layer) => summary.layers[layer]).map((layer) => `${summary.layers[layer]} ${layer}`),
    summary.facts ? `${summary.facts} fact` : "",
    summary.dimensions ? `${summary.dimensions} dimension` : "",
  ].filter(Boolean)
  return (
    <section className="insights" aria-label="Inferred schema">
      <div className="insights-head">
        <p>
          <strong>Inferred schema:</strong> {parts.join(" · ")}
        </p>
        {editable ? (
          <button type="button" className="secondary small" onClick={onInfer} disabled={busy}>
            <Icon name="refresh" size={13} /> {busy ? "Working…" : "Infer again"}
          </button>
        ) : null}
      </div>
      <p className="muted tiny">
        Worked out from table and column names and types, and kept with this data source. They are guesses: confirm the links that are right and reject the ones that
        are not, and set a layer by hand where the schema does not show it. Your choices are kept when the catalog is refreshed.
      </p>
      {live.length ? (
        <details className="link-list">
          <summary>
            {live.length} {live.length === 1 ? "link" : "links"}
          </summary>
          <ul>
            {live.map((link) => (
              <li key={link.id}>
                <span>
                  <strong>{name(link.from_id)?.table}</strong>.{link.from_column} <Icon name="chevronRight" size={11} /> <strong>{name(link.to_id)?.table}</strong>.{link.to_column}
                </span>
                <small className="muted">
                  {link.status === "confirmed" || link.status === "manual" ? "Confirmed" : strength(link.confidence)} · {link.kind} · {link.reasons[0]}
                </small>
                {editable ? (
                  <span className="link-actions">
                    {link.status !== "confirmed" ? (
                      <button type="button" className="ghost small" onClick={() => onLink(link, "confirmed")} aria-label={`Confirm ${link.from_column} links to ${name(link.to_id)?.table}`}>
                        Confirm
                      </button>
                    ) : null}
                    <button type="button" className="ghost small" onClick={() => onLink(link, "rejected")} aria-label={`${link.from_column} is not a link to ${name(link.to_id)?.table}`}>
                      Not a link
                    </button>
                  </span>
                ) : null}
              </li>
            ))}
          </ul>
        </details>
      ) : null}
      {rejected.length ? (
        <details className="link-list">
          <summary>{rejected.length} rejected</summary>
          <ul>
            {rejected.map((link) => (
              <li key={link.id}>
                <span>
                  {name(link.from_id)?.table}.{link.from_column} to {name(link.to_id)?.table}.{link.to_column}
                </span>
                {editable ? (
                  <button type="button" className="ghost small" onClick={() => onLink(link, "inferred")}>
                    Restore
                  </button>
                ) : null}
              </li>
            ))}
          </ul>
        </details>
      ) : null}
    </section>
  )
}
