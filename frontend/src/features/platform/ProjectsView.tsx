import { useState } from 'react'
import { organise, type Project } from '../../api/platform'
import { Alert, Badge, PaperPicker } from './common'
import { useAction, useLoad } from './hooks'

/** ORGANISE: projects with papers, reading status, tasks/milestones, progress and collections. */
export function ProjectsView() {
  const projects = useLoad(() => organise.projects(), [])
  const [selected, setSelected] = useState<string | null>(null)
  const [name, setName] = useState('')
  const [topic, setTopic] = useState('')
  const [busy, error, run] = useAction()
  const current = projects.data?.find((p) => p.id === selected) ?? null

  return (
    <div className="view pf-view">
      <div className="pf-grid">
        <section className="pf-card glass" aria-label="Projects">
          <h2 className="section-head">Projects</h2>
          <form
            className="pf-form"
            onSubmit={(e) => {
              e.preventDefault()
              void run(async () => {
                const created = await organise.createProject({ name: name.trim(), topic: topic.trim() || undefined })
                setName('')
                setTopic('')
                projects.reload()
                setSelected(created.id)
              })
            }}
          >
            <input className="pf-input" value={name} onChange={(e) => setName(e.target.value)} placeholder="New project name" aria-label="Project name" />
            <input className="pf-input" value={topic} onChange={(e) => setTopic(e.target.value)} placeholder="Topic (optional)" aria-label="Project topic" />
            <button type="submit" className="btn btn-dark btn-sm" disabled={busy || !name.trim()}>
              Create project
            </button>
          </form>
          <Alert>{error ?? projects.error}</Alert>
          <ul className="pf-list">
            {(projects.data ?? []).map((p) => (
              <li key={p.id}>
                <button type="button" className={`pf-item selectable ${p.id === selected ? 'active' : ''}`} style={{ width: '100%' }} onClick={() => setSelected(p.id)}>
                  <span className="pf-title">{p.name}</span>
                  <span className="pf-meta">
                    {p.status} · {p.paper_count} papers
                  </span>
                </button>
              </li>
            ))}
          </ul>
          {projects.data?.length === 0 && <p className="empty">No projects yet.</p>}
        </section>
        {current ? (
          <ProjectDetail key={current.id} project={current} onChanged={projects.reload} onDeleted={() => { setSelected(null); projects.reload() }} />
        ) : (
          <section className="pf-card glass">
            <p className="empty">Select or create a project to manage its papers, tasks and progress.</p>
          </section>
        )}
      </div>
    </div>
  )
}

function ProjectDetail({ project, onChanged, onDeleted }: { project: Project; onChanged: () => void; onDeleted: () => void }) {
  const papers = useLoad(() => organise.projectPapers(project.id), [project.id])
  const progress = useLoad(() => organise.progress(project.id), [project.id])
  const tasks = useLoad(() => organise.tasks(project.id), [project.id])
  const collections = useLoad(() => organise.collections(project.id), [project.id])
  const [adding, setAdding] = useState<string[]>([])
  const [taskTitle, setTaskTitle] = useState('')
  const [taskDue, setTaskDue] = useState('')
  const [taskKind, setTaskKind] = useState('task')
  const [collectionName, setCollectionName] = useState('')
  const [busy, error, run] = useAction()
  const [today] = useState(() => new Date().toISOString().slice(0, 10))
  const refreshAll = () => {
    papers.reload()
    progress.reload()
    tasks.reload()
    onChanged()
  }
  const p = progress.data

  return (
    <div className="pf-view">
      <section className="pf-card glass">
        <div className="pf-row spread">
          <h2 className="section-head">{project.name}</h2>
          <div className="pf-row">
            <select
              className="pf-select"
              value={project.status}
              aria-label="Project status"
              onChange={(e) => run(async () => { await organise.updateProject(project.id, { status: e.target.value }); onChanged() })}
            >
              {['planning', 'active', 'writing', 'completed', 'on_hold'].map((s) => (
                <option key={s} value={s}>
                  {s.replace('_', ' ')}
                </option>
              ))}
            </select>
            <button
              type="button"
              className="btn btn-text btn-sm btn-danger-text"
              onClick={() => {
                if (window.confirm(`Delete project “${project.name}”? Its papers stay in your library.`))
                  void run(async () => { await organise.deleteProject(project.id); onDeleted() })
              }}
            >
              Delete
            </button>
          </div>
        </div>
        {project.topic && <span className="pf-meta">Topic: {project.topic}</span>}
        <Alert>{error}</Alert>
        {p && (
          <div className="pf-stats" aria-label="Progress">
            <div className="pf-stat">
              <b>
                {p.papers.read}/{p.papers.total}
              </b>
              papers read ({p.papers.reading} in progress)
            </div>
            <div className="pf-stat">
              <b>
                {p.tasks.done}/{p.tasks.total}
              </b>
              tasks done{p.tasks.overdue.length ? ` · ${p.tasks.overdue.length} overdue` : ''}
            </div>
            <div className="pf-stat">
              <b>
                {p.literature_matrix.filled}/{p.literature_matrix.cells}
              </b>
              matrix cells filled
            </div>
            <div className="pf-stat">
              <b>
                {p.literature_review.written_sections}/{p.literature_review.sections}
              </b>
              review sections written
            </div>
          </div>
        )}
      </section>

      <section className="pf-card glass" aria-label="Project papers">
        <h3 className="section-head">Papers</h3>
        <ul className="pf-list">
          {(papers.data ?? []).map(({ paper, reading_status }) => (
            <li key={paper.id} className="pf-item">
              <span className="pf-title">{paper.title}</span>
              <div className="pf-row">
                <select
                  className="pf-select"
                  value={reading_status}
                  aria-label={`Reading status of ${paper.title}`}
                  onChange={(e) => run(async () => { await organise.setReading(project.id, paper.id, e.target.value); refreshAll() })}
                >
                  <option value="to_read">To read</option>
                  <option value="reading">Reading</option>
                  <option value="read">Read</option>
                </select>
                <button type="button" className="btn btn-text btn-sm" onClick={() => run(async () => { await organise.removeProjectPaper(project.id, paper.id); refreshAll() })}>
                  Remove
                </button>
              </div>
            </li>
          ))}
        </ul>
        <details>
          <summary className="small">Add papers from your library</summary>
          <PaperPicker selected={adding} onChange={setAdding} />
          <button
            type="button"
            className="btn btn-dark btn-sm"
            disabled={busy || adding.length === 0}
            onClick={() => run(async () => { await organise.addProjectPapers(project.id, adding); setAdding([]); refreshAll() })}
          >
            Add {adding.length || ''} paper(s)
          </button>
        </details>
      </section>

      <section className="pf-card glass" aria-label="Tasks">
        <h3 className="section-head">Tasks and milestones</h3>
        <form
          className="pf-row"
          onSubmit={(e) => {
            e.preventDefault()
            void run(async () => {
              await organise.createTask({ title: taskTitle.trim(), project_id: project.id, due_date: taskDue || null, kind: taskKind })
              setTaskTitle('')
              setTaskDue('')
              refreshAll()
            })
          }}
        >
          <input className="pf-input" value={taskTitle} onChange={(e) => setTaskTitle(e.target.value)} placeholder="New task" aria-label="Task title" style={{ flex: 1 }} />
          <select className="pf-select" value={taskKind} onChange={(e) => setTaskKind(e.target.value)} aria-label="Task kind">
            <option value="task">Task</option>
            <option value="milestone">Milestone</option>
            <option value="experiment">Experiment</option>
            <option value="goal">Goal</option>
          </select>
          <input className="pf-input" type="date" value={taskDue} onChange={(e) => setTaskDue(e.target.value)} aria-label="Due date" />
          <button type="submit" className="btn btn-dark btn-sm" disabled={busy || !taskTitle.trim()}>
            Add
          </button>
        </form>
        <ul className="pf-list">
          {(tasks.data ?? []).map((t) => (
            <li key={t.id} className="pf-item">
              <div className="pf-row spread">
                <label className="pf-row">
                  <input
                    type="checkbox"
                    checked={t.status === 'done'}
                    onChange={() => run(async () => { await organise.updateTask(t.id, { status: t.status === 'done' ? 'todo' : 'done' }); refreshAll() })}
                  />
                  <span style={{ textDecoration: t.status === 'done' ? 'line-through' : undefined }}>{t.title}</span>
                </label>
                <div className="pf-row">
                  <Badge tone="muted">{t.kind}</Badge>
                  {t.due_date && (
                    <Badge tone={t.status !== 'done' && t.due_date < today ? 'bad' : undefined}>
                      due {t.due_date}
                    </Badge>
                  )}
                  <button type="button" className="btn btn-text btn-sm" onClick={() => run(async () => { await organise.deleteTask(t.id); refreshAll() })}>
                    Delete
                  </button>
                </div>
              </div>
            </li>
          ))}
        </ul>
      </section>

      <section className="pf-card glass" aria-label="Collections">
        <h3 className="section-head">Collections</h3>
        <form
          className="pf-row"
          onSubmit={(e) => {
            e.preventDefault()
            void run(async () => {
              await organise.createCollection(collectionName.trim(), project.id)
              setCollectionName('')
              collections.reload()
            })
          }}
        >
          <input className="pf-input" value={collectionName} onChange={(e) => setCollectionName(e.target.value)} placeholder="New collection" aria-label="Collection name" />
          <button type="submit" className="btn btn-light btn-sm" disabled={!collectionName.trim()}>
            Create
          </button>
        </form>
        <ul className="pf-list">
          {(collections.data ?? []).map((c) => (
            <li key={c.id} className="pf-item">
              <div className="pf-row spread">
                <span>
                  {c.name} <span className="faint small">· {c.paper_count} papers</span>
                </span>
                <button type="button" className="btn btn-text btn-sm" onClick={() => run(async () => { await organise.deleteCollection(c.id); collections.reload() })}>
                  Delete
                </button>
              </div>
            </li>
          ))}
        </ul>
      </section>
    </div>
  )
}
