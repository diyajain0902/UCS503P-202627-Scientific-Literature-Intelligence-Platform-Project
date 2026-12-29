import { useState } from 'react'
import { alerts, type Subscription } from '../../api/platform'
import { useSession } from '../auth/session'
import { auth } from '../../api/platform'
import { Alert, Badge } from './common'
import { useAction, useLoad, when } from './hooks'

const KINDS: [Subscription['kind'], string, string][] = [
  ['topic', 'Topic', 'e.g. protein structure prediction'],
  ['keyword', 'Keyword', 'e.g. diffusion models'],
  ['author', 'Author', 'e.g. Ada Lovelace'],
  ['paper_citations', 'New citations of a paper', 'DOI or OpenAlex ID (W…)'],
]

/** DISCOVER: alerts on topics, authors and followed papers, with in-app notifications. */
export function AlertsView() {
  const subs = useLoad(() => alerts.list(), [])
  const notes = useLoad(() => alerts.notifications(), [])
  const { user, refresh } = useSession()
  const [kind, setKind] = useState<Subscription['kind']>('topic')
  const [value, setValue] = useState('')
  const [busy, error, run] = useAction()
  const [checkResult, setCheckResult] = useState<string | null>(null)
  const emailOn = user.preferences.email_notifications === true

  return (
    <div className="view pf-view">
      <div className="pf-grid">
        <section className="pf-card glass" aria-label="Alerts">
          <h2 className="section-head">Your alerts</h2>
          <form
            className="pf-form"
            onSubmit={(e) => {
              e.preventDefault()
              void run(async () => {
                await alerts.create(kind, value.trim())
                setValue('')
                subs.reload()
              })
            }}
          >
            <select className="pf-select" value={kind} onChange={(e) => setKind(e.target.value as Subscription['kind'])} aria-label="Alert type">
              {KINDS.map(([k, label]) => (
                <option key={k} value={k}>
                  {label}
                </option>
              ))}
            </select>
            <input
              className="pf-input"
              value={value}
              onChange={(e) => setValue(e.target.value)}
              placeholder={KINDS.find(([k]) => k === kind)?.[2]}
              aria-label="Alert value"
            />
            <button type="submit" className="btn btn-dark btn-sm" disabled={busy || value.trim().length < 2}>
              Add alert
            </button>
          </form>
          <Alert>{error ?? subs.error}</Alert>
          <ul className="pf-list">
            {(subs.data ?? []).map((s) => (
              <li key={s.id} className="pf-item">
                <span className="pf-title">{s.label}</span>
                <span className="pf-meta">
                  {KINDS.find(([k]) => k === s.kind)?.[1]} · {s.last_checked_at ? `checked ${when(s.last_checked_at)}` : 'not checked yet'}
                </span>
                <div className="pf-row">
                  <button type="button" className="btn btn-light btn-sm" onClick={() => alerts.update(s.id, !s.active).then(subs.reload)}>
                    {s.active ? 'Pause' : 'Resume'}
                  </button>
                  <button type="button" className="btn btn-text btn-sm" onClick={() => alerts.remove(s.id).then(subs.reload)}>
                    Delete
                  </button>
                  {!s.active && <Badge tone="muted">paused</Badge>}
                </div>
              </li>
            ))}
          </ul>
          <button
            type="button"
            className="btn btn-light btn-sm"
            disabled={busy || !subs.data?.length}
            onClick={() =>
              run(async () => {
                const out = await alerts.check()
                setCheckResult(
                  `Checked ${out.checked} alert(s): ${out.new_notifications} new paper(s)` +
                    (out.errors.length ? `; ${out.errors.length} source error(s): ${out.errors[0].message}` : ''),
                )
                notes.reload()
                subs.reload()
              })
            }
          >
            Check now
          </button>
          {checkResult && <p className="small">{checkResult}</p>}
          <label className="pf-row small">
            <input
              type="checkbox"
              checked={emailOn}
              onChange={(e) =>
                void auth
                  .updateMe({ preferences: { ...user.preferences, email_notifications: e.target.checked } })
                  .then(refresh)
              }
            />
            E-mail me a digest of new alerts (requires SMTP to be configured by your administrator)
          </label>
        </section>

        <section className="pf-card glass" aria-label="Notifications">
          <div className="pf-row spread">
            <h2 className="section-head">Notifications {notes.data ? `(${notes.data.unread} unread)` : ''}</h2>
            <button type="button" className="btn btn-text btn-sm" onClick={() => alerts.markRead().then(notes.reload)}>
              Mark all read
            </button>
          </div>
          <Alert>{notes.error}</Alert>
          <ul className="pf-list">
            {(notes.data?.items ?? []).map((n) => (
              <li key={n.id} className={`pf-item ${n.read ? '' : 'active'}`}>
                <span className="pf-title">{n.title}</span>
                {n.body && <span className="pf-meta">{n.body}</span>}
                <div className="pf-row">
                  {n.payload.paper?.url && (
                    <a className="btn btn-light btn-sm" href={n.payload.paper.url} target="_blank" rel="noreferrer noopener">
                      Open
                    </a>
                  )}
                  {!n.read && (
                    <button type="button" className="btn btn-text btn-sm" onClick={() => alerts.markRead([n.id]).then(notes.reload)}>
                      Mark read
                    </button>
                  )}
                  <span className="faint small">{when(n.created_at)}</span>
                </div>
              </li>
            ))}
          </ul>
          {notes.data?.items.length === 0 && <p className="empty">No notifications yet. Add an alert and press “Check now”.</p>}
        </section>
      </div>
    </div>
  )
}
