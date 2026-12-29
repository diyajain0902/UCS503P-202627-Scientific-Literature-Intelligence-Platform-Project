import { useState } from 'react'
import { errorMessage } from '../../api/client'
import { workspaces, type Workspace } from '../../api/platform'
import { useSession } from '../auth/session'
import { Alert, Badge, PaperPicker } from './common'
import { useAction, useLoad, when } from './hooks'

const ROLE_RANK = { viewer: 0, editor: 1, admin: 2, owner: 3 } as const

/** COLLABORATE: workspaces with roles, invitations, shared papers and an activity feed. */
export function WorkspacesView() {
  const list = useLoad(() => workspaces.list(), [])
  const [selected, setSelected] = useState<string | null>(null)
  const [name, setName] = useState('')
  const [busy, error, run] = useAction()
  const token = new URLSearchParams(window.location.search).get('token')
  const current = list.data?.find((w) => w.id === selected) ?? null

  return (
    <div className="view pf-view">
      {token && <AcceptInvite token={token} onAccepted={(id) => { list.reload(); setSelected(id) }} />}
      <div className="pf-grid">
        <section className="pf-card glass" aria-label="Workspaces">
          <h2 className="section-head">Workspaces</h2>
          <form
            className="pf-row"
            onSubmit={(e) => {
              e.preventDefault()
              void run(async () => {
                const created = await workspaces.create(name.trim())
                setName('')
                list.reload()
                setSelected(created.id)
              })
            }}
          >
            <input className="pf-input" value={name} onChange={(e) => setName(e.target.value)} placeholder="New workspace" aria-label="Workspace name" />
            <button type="submit" className="btn btn-dark btn-sm" disabled={busy || !name.trim()}>
              Create
            </button>
          </form>
          <Alert>{error ?? list.error}</Alert>
          <ul className="pf-list">
            {(list.data ?? []).map((w) => (
              <li key={w.id}>
                <button type="button" className={`pf-item selectable ${w.id === selected ? 'active' : ''}`} style={{ width: '100%' }} onClick={() => setSelected(w.id)}>
                  <span className="pf-title">{w.name}</span>
                  <span className="pf-meta">
                    {w.role} · {w.member_count} member(s)
                  </span>
                </button>
              </li>
            ))}
          </ul>
        </section>
        {current ? (
          <WorkspaceDetail key={current.id} workspace={current} onDeleted={() => { setSelected(null); list.reload() }} />
        ) : (
          <Activity />
        )}
      </div>
    </div>
  )
}

function AcceptInvite({ token, onAccepted }: { token: string; onAccepted: (id: string) => void }) {
  const preview = useLoad(() => workspaces.preview(token), [token])
  const [done, setDone] = useState<string | null>(null)
  const [busy, error, run] = useAction()
  return (
    <section className="pf-card glass-strong" aria-label="Invitation">
      <Alert>{error ?? preview.error}</Alert>
      {preview.data && !done && (
        <>
          <span>
            You have been invited to <b>{preview.data.workspace_name}</b> as {preview.data.role}.
          </span>
          {!preview.data.email_matches && <span className="text-bad small">This invitation was sent to a different e-mail address than the one you are signed in with.</span>}
          {preview.data.status !== 'pending' && <span className="text-bad small">This invitation is {preview.data.status}.</span>}
          <button
            type="button"
            className="btn btn-dark btn-sm"
            disabled={busy || !preview.data.email_matches || preview.data.status !== 'pending'}
            onClick={() =>
              run(async () => {
                const ws = await workspaces.accept(token)
                setDone(ws.name)
                window.history.replaceState(null, '', '/app/workspaces')
                onAccepted(ws.id)
              })
            }
          >
            Accept invitation
          </button>
        </>
      )}
      {done && <span className="text-ok">You joined {done}.</span>}
    </section>
  )
}

function WorkspaceDetail({ workspace, onDeleted }: { workspace: Workspace; onDeleted: () => void }) {
  const { user } = useSession()
  const members = useLoad(() => workspaces.members(workspace.id), [workspace.id])
  const canManage = ROLE_RANK[workspace.role] >= ROLE_RANK.admin
  const canEdit = ROLE_RANK[workspace.role] >= ROLE_RANK.editor
  const invitations = useLoad(() => (canManage ? workspaces.invitations(workspace.id) : Promise.resolve([])), [workspace.id])
  const papers = useLoad(() => workspaces.papers(workspace.id), [workspace.id])
  const [email, setEmail] = useState('')
  const [role, setRole] = useState('editor')
  const [link, setLink] = useState<string | null>(null)
  const [share, setShare] = useState<string[]>([])
  const [busy, error, run] = useAction()

  return (
    <div className="pf-view">
      <section className="pf-card glass">
        <div className="pf-row spread">
          <h2 className="section-head">{workspace.name}</h2>
          <div className="pf-row">
            <Badge>your role: {workspace.role}</Badge>
            {workspace.role === 'owner' && (
              <button
                type="button"
                className="btn btn-text btn-sm btn-danger-text"
                onClick={() => window.confirm(`Delete workspace “${workspace.name}” for every member?`) && run(async () => { await workspaces.remove(workspace.id); onDeleted() })}
              >
                Delete workspace
              </button>
            )}
          </div>
        </div>
        <Alert>{error}</Alert>
        <h3 className="section-head">Members</h3>
        <ul className="pf-list">
          {(members.data ?? []).map((m) => (
            <li key={m.user_id} className="pf-item">
              <div className="pf-row spread">
                <span>
                  {m.display_name} <span className="faint small">{m.email}</span>
                </span>
                {canManage && m.role !== 'owner' && m.user_id !== user.id ? (
                  <div className="pf-row">
                    <select
                      className="pf-select"
                      value={m.role}
                      aria-label={`Role of ${m.display_name}`}
                      onChange={(e) => run(async () => { await workspaces.setRole(workspace.id, m.user_id, e.target.value); members.reload() })}
                    >
                      <option value="viewer">viewer</option>
                      <option value="editor">editor</option>
                      <option value="admin">admin</option>
                    </select>
                    <button type="button" className="btn btn-text btn-sm" onClick={() => run(async () => { await workspaces.removeMember(workspace.id, m.user_id); members.reload() })}>
                      Remove
                    </button>
                  </div>
                ) : (
                  <Badge tone="muted">{m.role}</Badge>
                )}
              </div>
            </li>
          ))}
        </ul>
        {canManage && (
          <form
            className="pf-row"
            onSubmit={(e) => {
              e.preventDefault()
              void run(async () => {
                const inv = await workspaces.invite(workspace.id, email.trim(), role)
                setLink(inv.link ?? null)
                setEmail('')
                invitations.reload()
              })
            }}
          >
            <input className="pf-input" type="email" value={email} onChange={(e) => setEmail(e.target.value)} placeholder="colleague@university.edu" aria-label="Invite e-mail" style={{ flex: 1 }} />
            <select className="pf-select" value={role} onChange={(e) => setRole(e.target.value)} aria-label="Invite role">
              <option value="viewer">viewer</option>
              <option value="editor">editor</option>
              <option value="admin">admin</option>
            </select>
            <button type="submit" className="btn btn-dark btn-sm" disabled={busy || !email.includes('@')}>
              Invite
            </button>
          </form>
        )}
        {link && (
          <p className="notice small">
            Share this one-time link with the invitee (it only works for their e-mail address): <span className="mono">{link}</span>
          </p>
        )}
        {(invitations.data ?? []).filter((i) => i.status === 'pending').length > 0 && (
          <span className="small faint">
            Pending: {(invitations.data ?? []).filter((i) => i.status === 'pending').map((i) => `${i.email} (${i.role})`).join(', ')}
          </span>
        )}
      </section>

      <section className="pf-card glass" aria-label="Shared papers">
        <h3 className="section-head">Shared papers ({papers.data?.length ?? 0})</h3>
        <ul className="pf-list">
          {(papers.data ?? []).map((p) => (
            <li key={p.id} className="pf-item">
              {p.title}
            </li>
          ))}
        </ul>
        {canEdit && (
          <details>
            <summary className="small">Share papers from your library</summary>
            <PaperPicker selected={share} onChange={setShare} />
            <button
              type="button"
              className="btn btn-dark btn-sm"
              disabled={busy || share.length === 0}
              onClick={() => run(async () => { await workspaces.addPapers(workspace.id, share); setShare([]); papers.reload() })}
            >
              Share {share.length || ''} paper(s)
            </button>
          </details>
        )}
      </section>
      <Activity workspaceId={workspace.id} />
    </div>
  )
}

function Activity({ workspaceId }: { workspaceId?: string }) {
  const feed = useLoad(() => workspaces.activity(workspaceId), [workspaceId])
  return (
    <section className="pf-card glass" aria-label="Activity">
      <h3 className="section-head">Recent activity</h3>
      {feed.error && <span className="text-bad small">{errorMessage(feed.error)}</span>}
      <ul className="pf-list">
        {(feed.data ?? []).map((a) => (
          <li key={a.id} className="pf-item">
            <span className="small">
              <b>{a.actor_name ?? 'Someone'}</b> {a.summary}
            </span>
            <span className="pf-meta">
              {a.workspace_name} · {when(a.created_at)}
            </span>
          </li>
        ))}
      </ul>
      {feed.data?.length === 0 && <p className="empty">No activity yet.</p>}
    </section>
  )
}
