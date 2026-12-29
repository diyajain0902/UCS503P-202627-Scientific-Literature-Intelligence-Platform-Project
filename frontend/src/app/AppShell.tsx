import { useCallback, useEffect, useRef, useState } from 'react'
import { CompareView, type CompareSeed } from '../features/analysis/CompareView'
import { CorpusView } from '../features/corpus/CorpusView'
import { ExportBibButton } from '../features/corpus/ExportBibButton'
import { HomeView } from '../features/dashboard/HomeView'
import { HistoryView } from '../features/history/HistoryView'
import { AddPapersModal } from '../features/ingest/AddPapersModal'
import { AskView } from '../features/qa/AskView'
import type { AskRequest } from '../features/qa/QAPanel'
import { SettingsView } from '../features/settings/SettingsView'
import { BackendStatus } from '../features/status/BackendStatus'
import { useSession } from '../features/auth/session'
import { AlertsView } from '../features/platform/AlertsView'
import { ClaimsView } from '../features/platform/ClaimsView'
import { DiscoverView } from '../features/platform/DiscoverView'
import { GraphView } from '../features/platform/GraphView'
import { MatrixView } from '../features/platform/MatrixView'
import { ProjectsView } from '../features/platform/ProjectsView'
import { ReaderView } from '../features/platform/ReaderView'
import { ReferencesView } from '../features/platform/ReferencesView'
import { ResearchView } from '../features/platform/ResearchView'
import { WorkspacesView } from '../features/platform/WorkspacesView'
import { WritingView, type ProposalSeed } from '../features/platform/WritingView'
import { Wordmark } from '../ui/controls'
import type { Tone } from '../ui/tones'
import type { View } from './route'

/** Navigation grouped by module; the first group has no heading. */
const NAV: [string | null, [View, string, Tone][]][] = [
  [null, [['home', 'Home', 'lav']]],
  ['Discover', [['discover', 'Discover', 'sky'], ['alerts', 'Alerts', 'peach']]],
  [
    'Organise',
    [
      ['library', 'Library', 'peach'],
      ['projects', 'Projects', 'mint'],
      ['reader', 'Reader', 'lav'],
      ['references', 'References', 'sky'],
    ],
  ],
  [
    'Understand',
    [
      ['ask', 'Ask', 'mint'],
      ['compare', 'Compare', 'sky'],
      ['matrix', 'Matrix', 'peach'],
      ['research', 'Research & gaps', 'lav'],
    ],
  ],
  ['Innovate', [['graph', 'Knowledge graph', 'mint']]],
  ['Write', [['writing', 'Writing', 'lav'], ['claims', 'Claim check', 'rose']]],
  ['Collaborate', [['workspaces', 'Workspaces', 'sky'], ['history', 'History', 'lav']]],
]

const TITLES: Record<View, string> = {
  home: 'Home',
  ask: 'Ask',
  library: 'Library',
  compare: 'Compare',
  history: 'History',
  settings: 'Settings',
  discover: 'Discover',
  alerts: 'Alerts',
  projects: 'Projects',
  reader: 'Reader',
  references: 'References',
  matrix: 'Literature matrix',
  research: 'Research & gaps',
  graph: 'Knowledge graph',
  writing: 'Writing',
  claims: 'Claim check',
  workspaces: 'Workspaces',
  invite: 'Workspace invitation',
}

interface Props {
  view: View
  onNavigate: (view: View) => void
  onLanding: () => void
  initialAddOpen?: boolean
}

/** The dashboard: glass sidebar, page header with the status pill, one view at a time. */
export function AppShell({ view, onNavigate, onLanding, initialAddOpen = false }: Props) {
  const [version, setVersion] = useState(0)
  const changed = useCallback(() => setVersion((v) => v + 1), [])
  const [addOpen, setAddOpen] = useState(initialAddOpen)
  const [askRequest, setAskRequest] = useState<AskRequest | null>(null)
  const [askVisited, setAskVisited] = useState(view === 'ask')
  const [compareSeed, setCompareSeed] = useState<CompareSeed | null>(null)
  const [historyOpen, setHistoryOpen] = useState<string | null>(null)
  const [proposalSeed, setProposalSeed] = useState<ProposalSeed | null>(null)
  const nextId = useRef(1)
  const { user, signOut } = useSession()

  if (view === 'ask' && !askVisited) setAskVisited(true)
  useEffect(() => {
    document.title = `${TITLES[view]} · slip`
  }, [view])

  const ask = (question: string, send: boolean) => {
    setAskRequest({ id: nextId.current++, question, send })
    onNavigate('ask')
  }
  const navTo = (next: View) => {
    setHistoryOpen(null)
    setCompareSeed(null)
    setProposalSeed(null)
    onNavigate(next)
  }

  return (
    <div className="app">
      <aside className="sidebar">
        <nav className="sidebar-panel" aria-label="Main">
          <Wordmark onClick={onLanding} />
          {NAV.map(([group, items]) => (
            <div key={group ?? 'top'} role="group" aria-label={group ?? 'Start'}>
              {group && <div className="pf-nav-group">{group}</div>}
              {items.map(([id, label, tone]) => (
                <button
                  key={id}
                  type="button"
                  className={`nav-item tone-${tone}`}
                  aria-current={view === id ? 'page' : undefined}
                  onClick={() => navTo(id)}
                >
                  <span className="dot-sq" aria-hidden="true" />
                  {label}
                </button>
              ))}
            </div>
          ))}
          <div className="sidebar-foot">
            <button
              type="button"
              className="nav-item nav-settings"
              aria-current={view === 'settings' ? 'page' : undefined}
              onClick={() => navTo('settings')}
            >
              Settings
            </button>
            <div className="workspace" title={user.email}>
              <span className="avatar" aria-hidden="true">
                {user.display_name.slice(0, 2).toUpperCase()}
              </span>
              <span>{user.display_name}</span>
              <button type="button" className="btn btn-text btn-sm" onClick={() => void signOut()}>
                Sign out
              </button>
            </div>
          </div>
        </nav>
      </aside>

      <main className="main">
        <header className="page-header">
          <h1 className="page-title">{TITLES[view]}</h1>
          <div className="header-actions">
            {view === 'library' && (
              <>
                <ExportBibButton />
                <button type="button" className="btn btn-dark btn-pill" onClick={() => setAddOpen(true)}>
                  + Add papers
                </button>
              </>
            )}
            <BackendStatus />
          </div>
        </header>

        {view === 'home' && (
          <HomeView
            refreshKey={version}
            onAsk={(question) => ask(question, true)}
            onOpenAnswer={(id) => {
              setHistoryOpen(id)
              onNavigate('history')
            }}
            onNavigate={navTo}
            onAddPapers={() => {
              navTo('library')
              setAddOpen(true)
            }}
          />
        )}
        {askVisited && (
          <div hidden={view !== 'ask'}>
            <AskView request={askRequest} />
          </div>
        )}
        {view === 'library' && (
          <CorpusView
            refreshKey={version}
            onChanged={changed}
            onAskPaper={(paper) => ask(`In “${paper.title}”, `, false)}
            onComparePaper={(paper) => {
              setCompareSeed({ id: nextId.current++, paperId: paper.id })
              onNavigate('compare')
            }}
          />
        )}
        {view === 'compare' && <CompareView refreshKey={version} seed={compareSeed} />}
        {view === 'history' && <HistoryView refreshKey={version} openId={historyOpen} />}
        {view === 'settings' && <SettingsView />}
        {view === 'discover' && <DiscoverView />}
        {view === 'alerts' && <AlertsView />}
        {view === 'projects' && <ProjectsView />}
        {view === 'reader' && <ReaderView />}
        {view === 'references' && <ReferencesView />}
        {view === 'matrix' && <MatrixView />}
        {view === 'research' && (
          <ResearchView
            onWriteProposal={(gapId, title) => {
              setProposalSeed({ gapId, title })
              onNavigate('writing')
            }}
          />
        )}
        {view === 'graph' && <GraphView />}
        {view === 'writing' && <WritingView key={proposalSeed?.gapId ?? 'none'} seed={proposalSeed} />}
        {view === 'claims' && <ClaimsView />}
        {(view === 'workspaces' || view === 'invite') && <WorkspacesView />}
      </main>

      {addOpen && <AddPapersModal onClose={() => setAddOpen(false)} onImported={changed} />}
    </div>
  )
}
