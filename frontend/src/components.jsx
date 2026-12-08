export function Field({ label, hint, children, group = false }) {
  const Tag = group ? "div" : "label"
  return (
    <Tag className="field" role={group ? "group" : undefined} aria-label={group ? label : undefined}>
      <span>{label}</span>
      {children}
      {hint ? <small>{hint}</small> : null}
    </Tag>
  )
}

const ICONS = {
  send: "M12 19V5M5 12l7-7 7 7",
  stop: "M7 7h10v10H7z",
  attach: "M21 11.5l-8.6 8.6a5 5 0 01-7-7l8.6-8.6a3.3 3.3 0 014.7 4.7l-8.6 8.6a1.7 1.7 0 01-2.4-2.4l7.9-7.9",
  close: "M6 6l12 12M18 6L6 18",
  plus: "M12 5v14M5 12h14",
  gear: "M12 15a3 3 0 100-6 3 3 0 000 6zM19.4 15a1.7 1.7 0 00.3 1.8l.1.1a2 2 0 11-2.8 2.8l-.1-.1a1.7 1.7 0 00-1.8-.3 1.7 1.7 0 00-1 1.5V21a2 2 0 11-4 0v-.1a1.7 1.7 0 00-1.1-1.5 1.7 1.7 0 00-1.8.3l-.1.1a2 2 0 11-2.8-2.8l.1-.1a1.7 1.7 0 00.3-1.8 1.7 1.7 0 00-1.5-1H3a2 2 0 110-4h.1a1.7 1.7 0 001.5-1.1 1.7 1.7 0 00-.3-1.8l-.1-.1a2 2 0 112.8-2.8l.1.1a1.7 1.7 0 001.8.3H9a1.7 1.7 0 001-1.5V3a2 2 0 114 0v.1a1.7 1.7 0 001 1.5 1.7 1.7 0 001.8-.3l.1-.1a2 2 0 112.8 2.8l-.1.1a1.7 1.7 0 00-.3 1.8V9a1.7 1.7 0 001.5 1H21a2 2 0 110 4h-.1a1.7 1.7 0 00-1.5 1z",
  close: "M18 6L6 18M6 6l12 12",
  chevronLeft: "M15 18l-6-6 6-6",
  chevronRight: "M9 18l6-6-6-6",
  book: "M4 19.5A2.5 2.5 0 016.5 17H20V3H6.5A2.5 2.5 0 004 5.5v14zM20 17v4H6.5A2.5 2.5 0 014 18.5",
  cpu: "M9 3v2M15 3v2M9 19v2M15 19v2M3 9h2M3 15h2M19 9h2M19 15h2M7 5h10a2 2 0 012 2v10a2 2 0 01-2 2H7a2 2 0 01-2-2V7a2 2 0 012-2zM9 9h6v6H9z",
  plug: "M9 2v6M15 2v6M6 8h12v4a6 6 0 01-12 0V8zM12 18v4",
  thumbUp: "M7 22H4a2 2 0 01-2-2v-7a2 2 0 012-2h3M7 22V11l4-9a3 3 0 013 3v4h5.6a2 2 0 012 2.3l-1.4 9a2 2 0 01-2 1.7H7z",
  thumbDown: "M17 2h3a2 2 0 012 2v7a2 2 0 01-2 2h-3M17 2v11l-4 9a3 3 0 01-3-3v-4H4.4a2 2 0 01-2-2.3l1.4-9A2 2 0 015.8 2H17z",
  gauge: "M3 3v18h18M7 15l4-4 3 3 5-6",
  drive: "M8 3h8l6 10.5-4 7H6l-4-7L8 3zM8 3l6 10.5M16 3L10 13.5M2 13.5h12",
  folder: "M3 6a2 2 0 012-2h4l2 2h8a2 2 0 012 2v9a2 2 0 01-2 2H5a2 2 0 01-2-2V6z",
  file: "M14 3H7a2 2 0 00-2 2v14a2 2 0 002 2h10a2 2 0 002-2V8l-5-5zM14 3v5h5",
  sliders: "M4 21v-7M4 10V3M12 21v-9M12 8V3M20 21v-5M20 12V3M1 14h6M9 8h6M17 16h6",
  history: "M3 12a9 9 0 109-9 9.7 9.7 0 00-6.7 2.8L3 8M3 3v5h5M12 7v5l3 2",
  trash: "M3 6h18M8 6V4h8v2M6 6l1 14h10l1-14",
  lock: "M5 11h14v10H5zM8 11V7a4 4 0 018 0v4",
  globe: "M12 21a9 9 0 100-18 9 9 0 000 18zM3 12h18M12 3a14 14 0 010 18M12 3a14 14 0 000 18",
  database: "M12 8c4.4 0 8-1.3 8-3s-3.6-3-8-3-8 1.3-8 3 3.6 3 8 3zM4 5v14c0 1.7 3.6 3 8 3s8-1.3 8-3V5M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3",
  table: "M3 5a2 2 0 012-2h14a2 2 0 012 2v14a2 2 0 01-2 2H5a2 2 0 01-2-2V5zM3 10h18M3 15h18M9 10v11",
  download: "M12 3v12M7 10l5 5 5-5M5 21h14",
  code: "M16 18l6-6-6-6M8 6l-6 6 6 6",
  check: "M20 6L9 17l-5-5",
  chart: "M3 3v18h18M7 16V11M12 16V7M17 16v-3",
  refresh: "M21 12a9 9 0 11-3-6.7M21 3v6h-6",
  layout: "M3 3h8v8H3zM13 3h8v5h-8zM13 10h8v11h-8zM3 13h8v8H3z",
  arrowUp: "M12 19V5M6 11l6-6 6 6",
  arrowDown: "M12 5v14M6 13l6 6 6-6",
}

export function Icon({ name, size = 16 }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d={ICONS[name]} />
    </svg>
  )
}

// Private items are seen by their owner and admins. Public items are seen and used by
// everyone, and changed only by their owner or an admin. The server enforces this.
export function Sharing({ value, onChange, noun, owner, users, onOwner }) {
  return (
    <fieldset className="sharing">
      <legend>Who can use this {noun}</legend>
      <label>
        <input type="radio" name="visibility" value="private" checked={value === "private"} onChange={() => onChange("private")} />
        <Icon name="lock" size={14} />
        <span>
          <strong>Private</strong> Only you and admins can see it.
        </span>
      </label>
      <label>
        <input type="radio" name="visibility" value="public" checked={value === "public"} onChange={() => onChange("public")} />
        <Icon name="globe" size={14} />
        <span>
          <strong>Public</strong> Everyone can see and use it. Only the owner and admins can change it.
        </span>
      </label>
      {users ? (
        <Field label="Owner" hint="As an admin you can hand it to another user.">
          <select value={owner} onChange={(event) => onOwner(event.target.value)}>
            {users.some((item) => item.username === owner) ? null : <option value={owner}>{owner}</option>}
            {users.map((item) => (
              <option key={item.username} value={item.username}>
                {item.username}
              </option>
            ))}
          </select>
        </Field>
      ) : null}
    </fieldset>
  )
}

export function SharingBadge({ item, me }) {
  const mine = !me || item.owner === me
  return (
    <span className={`badge ${item.visibility}`} title={mine ? undefined : `Owned by ${item.owner}`}>
      <Icon name={item.visibility === "public" ? "globe" : "lock"} size={11} />
      {item.visibility === "public" ? "Public" : "Private"}
      {mine ? "" : ` · ${item.owner}`}
    </span>
  )
}
