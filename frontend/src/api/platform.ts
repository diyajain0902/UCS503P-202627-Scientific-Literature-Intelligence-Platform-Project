// Typed client for the platform modules (auth, discover, organise, understand, innovate, write,
// collaborate). Shapes mirror the backend routers under backend/app/api/v1/.

import { apiDownload, apiJson } from './client'

const q = (params: Record<string, string | number | boolean | null | undefined | string[]>) => {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === '') continue
    if (Array.isArray(value)) value.forEach((v) => search.append(key, v))
    else search.set(key, String(value))
  }
  const text = search.toString()
  return text ? `?${text}` : ''
}
const id = encodeURIComponent

// ---- auth -----------------------------------------------------------------------------------

export interface User {
  id: string
  email: string
  display_name: string
  preferences: Record<string, unknown>
}

export const auth = {
  me: () => apiJson<User>('/auth/me'),
  login: (email: string, password: string) =>
    apiJson<{ user: User }>('/auth/login', 'POST', { email, password }),
  register: (email: string, password: string, display_name: string) =>
    apiJson<{ user: User }>('/auth/register', 'POST', { email, password, display_name }),
  logout: () => apiJson<void>('/auth/logout', 'POST'),
  updateMe: (body: { display_name?: string; preferences?: Record<string, unknown> }) =>
    apiJson<User>('/auth/me', 'PATCH', body),
}

// ---- background jobs ------------------------------------------------------------------------

export interface BackgroundJob {
  id: string
  kind: string
  status: 'queued' | 'running' | 'completed' | 'failed' | string
  progress: number
  message: string | null
  error: string | null
  result: Record<string, unknown>
}

export const jobs = {
  get: (jobId: string) => apiJson<BackgroundJob>(`/background-jobs/${id(jobId)}`),
}

/** Polls a background job until it finishes; resolves with the final job. */
export async function waitForJob(
  jobId: string,
  onProgress?: (job: BackgroundJob) => void,
  intervalMs = 1500,
): Promise<BackgroundJob> {
  for (;;) {
    const job = await jobs.get(jobId)
    onProgress?.(job)
    if (job.status === 'completed' || job.status === 'failed') return job
    await new Promise((resolve) => setTimeout(resolve, intervalMs))
  }
}

// ---- discover -------------------------------------------------------------------------------

export interface DiscoveredPaper {
  key: string
  title: string
  authors: string[]
  year: number | null
  publication_date: string | null
  venue: string | null
  publication_type: string | null
  abstract: string | null
  citation_count: number | null
  url: string | null
  pdf_url: string | null
  open_access: boolean | null
  ids: Record<string, string>
  providers: string[]
  missing_fields: string[]
  /** Paper ID when this work is already in the user's library. */
  in_library: string | null
  explanation: string | null
}

export interface SourceStatus {
  name: string
  status: 'ok' | 'error' | 'skipped'
  count?: number
  message: string | null
}

export interface SearchQuery {
  text: string
  mode?: 'all' | 'title' | 'author' | 'doi' | 'keywords'
  year_from?: number | null
  year_to?: number | null
  venue?: string | null
  publication_type?: string | null
  open_access?: boolean
  min_citations?: number | null
  author?: string | null
  must_mention?: string[]
  sort?: 'relevance' | 'date' | 'citations'
  page?: number
  page_size?: number
  sources?: string[] | null
}

export interface SearchResults {
  results: DiscoveredPaper[]
  sources: SourceStatus[]
  total?: number
  message?: string
}

export interface SavedSearch {
  id: string
  name: string
  query: string
  filters: Record<string, unknown>
  created_at: string
}

export const discover = {
  sources: () => apiJson<{ name: string; available: boolean; reason: string | null }[]>('/discover/sources'),
  search: (query: SearchQuery) => apiJson<SearchResults>('/discover/search', 'POST', query),
  import: (ids: Record<string, string>) =>
    apiJson<{ kind: string; paper_id: string | null; job_id?: string; created?: boolean }>(
      '/discover/import',
      'POST',
      { ids },
    ),
  explore: (relation: string, ids: Record<string, string>, paperId?: string) =>
    apiJson<SearchResults>('/discover/explore', 'POST', { relation, ids, paper_id: paperId, limit: 20 }),
  recommendations: () => apiJson<SearchResults>('/discover/recommendations'),
  feedback: (action: 'saved' | 'dismissed' | 'relevant' | 'irrelevant', paper: DiscoveredPaper) =>
    apiJson<unknown>('/discover/feedback', 'POST', { action, paper }),
  interests: () => apiJson<{ id: string; label: string; weight: number }[]>('/discover/interests'),
  addInterest: (label: string) => apiJson<unknown>('/discover/interests', 'POST', { label }),
  removeInterest: (interestId: string) => apiJson<void>(`/discover/interests/${id(interestId)}`, 'DELETE'),
  savedSearches: () => apiJson<SavedSearch[]>('/discover/saved-searches'),
  saveSearch: (name: string, search: SearchQuery) =>
    apiJson<SavedSearch>('/discover/saved-searches', 'POST', { name, search }),
  runSaved: (savedId: string) => apiJson<SearchResults>(`/discover/saved-searches/${id(savedId)}/run`, 'POST'),
  deleteSaved: (savedId: string) => apiJson<void>(`/discover/saved-searches/${id(savedId)}`, 'DELETE'),
  history: () => apiJson<{ id: string; query: string; filters: Record<string, unknown>; result_count: number; created_at: string }[]>('/discover/history'),
  clearHistory: () => apiJson<void>('/discover/history', 'DELETE'),
}

// ---- alerts ----------------------------------------------------------------------------------

export interface Subscription {
  id: string
  kind: 'topic' | 'keyword' | 'author' | 'paper_citations'
  value: string
  label: string
  active: boolean
  last_checked_at: string | null
}

export interface Notification {
  id: string
  kind: string
  title: string
  body: string | null
  payload: { paper?: Partial<DiscoveredPaper> }
  read: boolean
  created_at: string
}

export const alerts = {
  list: () => apiJson<Subscription[]>('/alerts'),
  create: (kind: Subscription['kind'], value: string) => apiJson<Subscription>('/alerts', 'POST', { kind, value }),
  update: (subId: string, active: boolean) => apiJson<Subscription>(`/alerts/${id(subId)}`, 'PATCH', { active }),
  remove: (subId: string) => apiJson<void>(`/alerts/${id(subId)}`, 'DELETE'),
  check: () =>
    apiJson<{ checked: number; new_notifications: number; errors: { message: string }[] }>('/alerts/check', 'POST'),
  notifications: (unreadOnly = false) =>
    apiJson<{ unread: number; items: Notification[] }>(`/notifications${q({ unread_only: unreadOnly })}`),
  markRead: (ids?: string[]) => apiJson<{ updated: number }>('/notifications/read', 'POST', { ids }),
}

// ---- organise --------------------------------------------------------------------------------

export interface Project {
  id: string
  name: string
  description: string | null
  topic: string | null
  objectives: string[]
  research_questions: string[]
  status: string
  archived: boolean
  paper_count: number
  workspace_id: string | null
  updated_at: string
}

export interface Task {
  id: string
  title: string
  kind: string
  priority: string
  status: 'todo' | 'in_progress' | 'blocked' | 'done'
  due_date: string | null
  project_id: string | null
}

export interface Progress {
  papers: { total: number; to_read: number; reading: number; read: number }
  tasks: {
    total: number
    done: number
    overdue: { id: string; title: string; due_date: string }[]
    upcoming: { id: string; title: string; due_date: string }[]
  }
  literature_matrix: { cells: number; filled: number }
  literature_review: { documents: number; sections: number; written_sections: number }
}

export interface Collection {
  id: string
  name: string
  description: string | null
  paper_count: number
  project_id: string | null
}

export interface LibraryPaper {
  id: string
  title: string
  authors: string[]
  year?: number | null
}

export const organise = {
  projects: () => apiJson<Project[]>('/projects'),
  createProject: (body: { name: string; topic?: string; description?: string; workspace_id?: string | null }) =>
    apiJson<Project>('/projects', 'POST', body),
  updateProject: (projectId: string, body: Partial<Project>) => apiJson<Project>(`/projects/${id(projectId)}`, 'PATCH', body),
  deleteProject: (projectId: string) => apiJson<void>(`/projects/${id(projectId)}`, 'DELETE'),
  projectPapers: (projectId: string) =>
    apiJson<{ paper: LibraryPaper; reading_status: string }[]>(`/projects/${id(projectId)}/papers`),
  addProjectPapers: (projectId: string, paperIds: string[]) =>
    apiJson<unknown>(`/projects/${id(projectId)}/papers`, 'POST', { paper_ids: paperIds }),
  removeProjectPaper: (projectId: string, paperId: string) =>
    apiJson<void>(`/projects/${id(projectId)}/papers/${id(paperId)}`, 'DELETE'),
  setReading: (projectId: string, paperId: string, reading_status: string) =>
    apiJson<unknown>(`/projects/${id(projectId)}/papers/${id(paperId)}`, 'PATCH', { reading_status }),
  progress: (projectId: string) => apiJson<Progress>(`/projects/${id(projectId)}/progress`),
  tasks: (projectId: string) => apiJson<Task[]>(`/tasks${q({ project_id: projectId })}`),
  createTask: (body: { title: string; project_id: string; due_date?: string | null; kind?: string; priority?: string }) =>
    apiJson<Task>('/tasks', 'POST', body),
  updateTask: (taskId: string, body: Partial<Task>) => apiJson<Task>(`/tasks/${id(taskId)}`, 'PATCH', body),
  deleteTask: (taskId: string) => apiJson<void>(`/tasks/${id(taskId)}`, 'DELETE'),
  collections: (projectId?: string) => apiJson<Collection[]>(`/collections${q({ project_id: projectId })}`),
  createCollection: (name: string, projectId?: string) =>
    apiJson<Collection>('/collections', 'POST', { name, project_id: projectId }),
  deleteCollection: (collectionId: string) => apiJson<void>(`/collections/${id(collectionId)}`, 'DELETE'),
  collectionPapers: (collectionId: string) => apiJson<LibraryPaper[]>(`/collections/${id(collectionId)}/papers`),
  addCollectionPapers: (collectionId: string, paperIds: string[]) =>
    apiJson<unknown>(`/collections/${id(collectionId)}/papers`, 'POST', { paper_ids: paperIds }),
}

// ---- annotations (reader) ------------------------------------------------------------------

export interface Annotation {
  id: string
  paper_id: string
  author_name: string
  parent_id: string | null
  kind: 'highlight' | 'note' | 'bookmark' | 'comment'
  page: number
  color: string | null
  selected_text: string | null
  rects: { x: number; y: number; w: number; h: number }[]
  body: string | null
  resolved: boolean
  created_at: string
}

export const annotations = {
  list: (paperId: string) => apiJson<Annotation[]>(`/annotations${q({ paper_id: paperId })}`),
  create: (body: {
    paper_id: string
    kind: Annotation['kind']
    page: number
    selected_text?: string | null
    rects?: Annotation['rects']
    body?: string | null
    color?: string | null
    parent_id?: string | null
  }) => apiJson<Annotation>('/annotations', 'POST', body),
  update: (annotationId: string, body: { body?: string; resolved?: boolean }) =>
    apiJson<Annotation>(`/annotations/${id(annotationId)}`, 'PATCH', body),
  remove: (annotationId: string) => apiJson<void>(`/annotations/${id(annotationId)}`, 'DELETE'),
}

// ---- matrix ---------------------------------------------------------------------------------

export interface Citation {
  label?: string
  chunk_id?: string
  paper_id?: string
  paper_title?: string
  page_start?: number
  page_end?: number
  text?: string
}

export interface MatrixCell {
  id: string
  value: string | null
  status: 'pending' | 'found' | 'not_reported' | 'manual' | 'error'
  citations: Citation[]
  source: string | null
  error: string | null
}

export interface Matrix {
  id: string
  name: string
  status_counts: Record<string, number>
  columns: { id: string; key: string; label: string; kind: string; instruction: string | null; ai: boolean }[]
  rows: {
    id: string
    paper_id: string
    title: string
    authors: string[]
    year: number | null
    has_full_text: boolean
    cells: Record<string, MatrixCell>
  }[]
  updated_at: string
}

export interface FillResult {
  queued_cells: number
  job: { id: string; status: string } | null
}

export const matrix = {
  presets: () => apiJson<{ key: string; label: string; description?: string }[]>('/matrices/presets'),
  list: () => apiJson<{ id: string; name: string; updated_at: string; rows?: number }[]>('/matrices'),
  create: (body: { name: string; paper_ids: string[]; columns: string[]; custom_columns: { label: string; instruction: string | null }[] }) =>
    apiJson<Matrix & { fill?: FillResult }>('/matrices', 'POST', body),
  get: (matrixId: string) => apiJson<Matrix>(`/matrices/${id(matrixId)}`),
  remove: (matrixId: string) => apiJson<void>(`/matrices/${id(matrixId)}`, 'DELETE'),
  addColumn: (matrixId: string, label: string, instruction: string | null) =>
    apiJson<{ fill?: FillResult }>(`/matrices/${id(matrixId)}/columns`, 'POST', { label, instruction }),
  removeColumn: (matrixId: string, columnId: string) =>
    apiJson<void>(`/matrices/${id(matrixId)}/columns/${id(columnId)}`, 'DELETE'),
  setCell: (matrixId: string, cellId: string, value: string | null) =>
    apiJson<MatrixCell>(`/matrices/${id(matrixId)}/cells/${id(cellId)}`, 'PATCH', { value }),
  fill: (matrixId: string, regenerate = false) =>
    apiJson<FillResult>(`/matrices/${id(matrixId)}/fill`, 'POST', { regenerate }),
  export: (matrixId: string, format: 'csv' | 'xlsx' | 'pdf') =>
    apiDownload(`/matrices/${id(matrixId)}/export${q({ format })}`, `matrix.${format}`),
}

// ---- references -----------------------------------------------------------------------------

export interface Reference {
  id: string
  citekey: string
  title: string | null
  authors: { family?: string | null; given?: string | null; literal?: string | null }[]
  year: number | null
  journal: string | null
  booktitle: string | null
  doi: string | null
  entry_type: string
  paper_id: string | null
  missing: string[]
}

export interface BibEntry {
  id: string
  number: number | null
  citekey: string
  text: string
  in_text: string
}

export const references = {
  list: () => apiJson<Reference[]>('/references'),
  fromPapers: (paperIds: string[]) =>
    apiJson<{ created: Reference[]; skipped_duplicates: number }>('/references/from-papers', 'POST', { paper_ids: paperIds }),
  import: (file: File) => {
    const form = new FormData()
    form.append('file', file)
    return apiJson<{ format: string; created: number; skipped_duplicates: number; errors: string[] }>(
      '/references/import',
      'POST',
      form,
    )
  },
  bibliography: (style: string, ids?: string[]) =>
    apiJson<{ style: string; entries: BibEntry[] }>('/references/bibliography', 'POST', { style, ids }),
  export: (format: string, ids?: string[]) =>
    apiDownload('/references/export', `references.${format === 'bibtex' ? 'bib' : format === 'ris' ? 'ris' : 'json'}`, 'POST', { format, ids }),
  duplicates: () => apiJson<Reference[][]>('/references/duplicates'),
  merge: (keep_id: string, remove_ids: string[]) => apiJson<unknown>('/references/merge', 'POST', { keep_id, remove_ids }),
  remove: (refId: string) => apiJson<void>(`/references/${id(refId)}`, 'DELETE'),
}

// ---- research --------------------------------------------------------------------------------

export interface ResearchAnalysis {
  id: string
  kind: string
  title: string
  question: string | null
  paper_ids: string[]
  status: 'running' | 'completed' | 'insufficient_evidence' | 'failed'
  reason: string | null
  created_at: string
  result?: Record<string, unknown>
}

export interface Gap {
  id: string
  gap_type: 'explicit' | 'inferred' | 'opportunity' | string
  title: string
  description: string
  why_it_matters: string | null
  research_questions: string[]
  methodological_directions: string[]
  confidence: number
  evidence_coverage: number | null
  novelty_note: string
  user_status: string | null
  evidence: { paper_id: string | null; paper_title: string | null; page_start: number | null; page_end: number | null; passage: string; role: string }[]
}

export interface GapReport {
  id: string
  title: string
  topic: string
  status: string
  reason: string | null
  summary: string | null
  created_at: string
  gaps?: Gap[]
}

export const research = {
  compare: (paper_ids: string[]) =>
    apiJson<{ analysis_id: string; job_id: string }>('/research/methodology-comparisons', 'POST', { paper_ids }),
  evidence: (question: string, paper_ids: string[]) =>
    apiJson<{ analysis_id: string; job_id: string }>('/research/evidence', 'POST', { question, paper_ids }),
  trends: (topic: string | null, include_external: boolean) =>
    apiJson<Record<string, unknown>>('/research/trends', 'POST', { topic: topic || null, include_external, save: true }),
  analyses: (kind?: string) => apiJson<ResearchAnalysis[]>(`/research/analyses${q({ kind })}`),
  analysis: (analysisId: string) => apiJson<ResearchAnalysis>(`/research/analyses/${id(analysisId)}`),
  removeAnalysis: (analysisId: string) => apiJson<void>(`/research/analyses/${id(analysisId)}`, 'DELETE'),
  gaps: (topic: string, paper_ids: string[]) =>
    apiJson<{ report_id: string; job_id: string }>('/research/gaps', 'POST', { topic, paper_ids }),
  gapReports: () => apiJson<GapReport[]>('/research/gap-reports'),
  gapReport: (reportId: string) => apiJson<GapReport>(`/research/gap-reports/${id(reportId)}`),
  reviewGap: (gapId: string, decision: 'accepted' | 'rejected' | null) =>
    apiJson<unknown>(`/research/gaps/${id(gapId)}`, 'PATCH', { decision }),
}

// ---- writing ---------------------------------------------------------------------------------

export interface Section {
  id: string
  key: string | null
  heading: string
  content: string
  kind: string
  generated: boolean
  edited: boolean
  notes: string[]
}

export interface WritingDoc {
  id: string
  kind: 'proposal' | 'literature_review' | 'manuscript'
  title: string
  status: string
  version: number
  citation_style: string
  template: string
  paper_ids: string[]
  generation: { status: string; error?: string | null } | null
  updated_at: string
  abstract?: string | null
  sections?: Section[]
  rendered?: { sections: { heading: string; paragraphs: string[] }[]; references: { id: string; text: string }[]; missing_citations: string[] }
}

export interface QualityIssue {
  severity: 'error' | 'warning' | 'info'
  type: string
  section?: string
  message: string
  excerpt?: string
}

export const writing = {
  list: () => apiJson<WritingDoc[]>('/writing/documents'),
  create: (body: {
    kind: WritingDoc['kind']
    title: string
    topic?: string
    paper_ids: string[]
    citation_style: string
    template: string
    gap_id?: string | null
    generate: boolean
  }) => apiJson<WritingDoc & { generation_job?: { job_id: string } }>('/writing/documents', 'POST', body),
  get: (docId: string) => apiJson<WritingDoc>(`/writing/documents/${id(docId)}`),
  update: (docId: string, body: Record<string, unknown>) => apiJson<WritingDoc>(`/writing/documents/${id(docId)}`, 'PATCH', body),
  remove: (docId: string) => apiJson<void>(`/writing/documents/${id(docId)}`, 'DELETE'),
  generate: (docId: string, section_ids?: string[]) =>
    apiJson<{ job_id: string }>(`/writing/documents/${id(docId)}/generate`, 'POST', { section_ids }),
  quality: (docId: string) =>
    apiJson<{ issues: QualityIssue[]; stats: Record<string, number>; note: string }>(`/writing/documents/${id(docId)}/quality-check`, 'POST'),
  export: (docId: string, format: string, style?: string, template?: string) =>
    apiDownload(`/writing/documents/${id(docId)}/export${q({ format, style, template })}`, `document.${format}`),
  assist: (action: string, text: string) =>
    apiJson<{ suggestion: string; notes: string[]; warnings: string[] }>('/writing/assist', 'POST', { action, text }),
  suggestCitations: (text: string) =>
    apiJson<{ suggestions: { paper_id: string; paper_title: string; page_start: number; passage: string; marker: string }[]; note: string }>(
      '/writing/suggest-citations',
      'POST',
      { text },
    ),
}

// ---- knowledge graph & claims -----------------------------------------------------------

export interface GraphElements {
  scope: string
  elements: {
    nodes: { data: { id: string; label: string; type: string; degree: number; paper_id: string | null } }[]
    edges: { data: { id: string; source: string; target: string; type: string; verified: boolean; origin: string; weight: number; provenance: Record<string, unknown> } }[]
  }
  counts: { nodes: number; edges: number; verified_edges: number }
  legend: Record<string, string>
}

export const graph = {
  build: (workspace_id?: string | null) => apiJson<{ job_id: string }>('/graph/build', 'POST', { workspace_id }),
  get: (verifiedOnly: boolean, workspaceId?: string | null) =>
    apiJson<GraphElements>(`/graph${q({ verified_only: verifiedOnly, workspace_id: workspaceId })}`),
  node: (nodeId: string) =>
    apiJson<{ node: { label: string; type: string }; relations: { id: string; type: string; direction: string; verified: boolean; origin: string; provenance: Record<string, unknown>; other: { id: string; label: string; type: string } }[] }>(
      `/graph/nodes/${id(nodeId)}`,
    ),
  addEdge: (source: string, target: string, edge_type: string, note?: string) =>
    apiJson<unknown>('/graph/edges', 'POST', { source, target, edge_type, note }),
}

export type Verdict =
  | 'SUPPORTED'
  | 'PARTIALLY_SUPPORTED'
  | 'CONTRADICTED'
  | 'NOT_ENOUGH_EVIDENCE'
  | 'CITATION_NOT_FOUND'
  | 'CITATION_MISMATCH'

export interface ClaimItem {
  id: string
  claim_text: string
  citation_text: string | null
  verdict: Verdict
  final_verdict: Verdict
  confidence: number
  explanation: string
  evidence: (Citation & { decisive?: boolean })[]
  suggested_correction: string | null
  human_verdict: Verdict | null
  human_note: string | null
}

export interface ClaimReport {
  id: string
  title: string
  status: 'running' | 'completed' | 'failed'
  reason: string | null
  source_kind: string
  created_at: string
  summary: Partial<Record<Verdict, number>>
  note: string
  items?: ClaimItem[]
}

export const claims = {
  list: () => apiJson<ClaimReport[]>('/claims/reports'),
  fromText: (title: string, text: string) => apiJson<{ report_id: string; job_id: string }>('/claims/reports', 'POST', { title, text }),
  fromDocument: (title: string, document_id: string) =>
    apiJson<{ report_id: string; job_id: string }>('/claims/reports', 'POST', { title, document_id }),
  upload: (title: string, file: File) => {
    const form = new FormData()
    form.append('file', file)
    form.append('title', title)
    return apiJson<{ report_id: string; job_id: string }>('/claims/reports/upload', 'POST', form)
  },
  get: (reportId: string) => apiJson<ClaimReport>(`/claims/reports/${id(reportId)}`),
  remove: (reportId: string) => apiJson<void>(`/claims/reports/${id(reportId)}`, 'DELETE'),
  review: (itemId: string, human_verdict: Verdict | null, human_note: string | null) =>
    apiJson<ClaimItem>(`/claims/items/${id(itemId)}`, 'PATCH', { human_verdict, human_note }),
  export: (reportId: string) => apiDownload(`/claims/reports/${id(reportId)}/export`, 'claim-report.csv'),
}

// ---- collaborate ---------------------------------------------------------------------------

export interface Workspace {
  id: string
  name: string
  description: string | null
  topic: string | null
  role: 'owner' | 'admin' | 'editor' | 'viewer'
  member_count: number
}

export interface Member {
  user_id: string
  email: string
  display_name: string
  role: string
}

export interface Invitation {
  id: string
  email: string
  role: string
  status: string
  expires_at: string
  link?: string | null
  emailed?: boolean
}

export interface Activity {
  id: string
  workspace_name: string
  actor_name: string | null
  verb: string
  summary: string
  created_at: string
}

export const workspaces = {
  list: () => apiJson<Workspace[]>('/workspaces'),
  create: (name: string, topic?: string) => apiJson<Workspace>('/workspaces', 'POST', { name, topic }),
  remove: (workspaceId: string) => apiJson<void>(`/workspaces/${id(workspaceId)}`, 'DELETE'),
  members: (workspaceId: string) => apiJson<Member[]>(`/workspaces/${id(workspaceId)}/members`),
  setRole: (workspaceId: string, userId: string, role: string) =>
    apiJson<void>(`/workspaces/${id(workspaceId)}/members/${id(userId)}`, 'PATCH', { role }),
  removeMember: (workspaceId: string, userId: string) =>
    apiJson<void>(`/workspaces/${id(workspaceId)}/members/${id(userId)}`, 'DELETE'),
  invite: (workspaceId: string, email: string, role: string) =>
    apiJson<Invitation>(`/workspaces/${id(workspaceId)}/invitations`, 'POST', { email, role }),
  invitations: (workspaceId: string) => apiJson<Invitation[]>(`/workspaces/${id(workspaceId)}/invitations`),
  preview: (token: string) =>
    apiJson<{ workspace_name: string; role: string; email_matches: boolean; status: string }>('/invitations/preview', 'POST', { token }),
  accept: (token: string) => apiJson<Workspace>('/invitations/accept', 'POST', { token }),
  papers: (workspaceId: string) => apiJson<LibraryPaper[]>(`/workspaces/${id(workspaceId)}/papers`),
  addPapers: (workspaceId: string, paperIds: string[]) =>
    apiJson<unknown>(`/workspaces/${id(workspaceId)}/papers`, 'POST', { paper_ids: paperIds }),
  activity: (workspaceId?: string) => apiJson<Activity[]>(`/workspace-activity${q({ workspace_id: workspaceId })}`),
}
