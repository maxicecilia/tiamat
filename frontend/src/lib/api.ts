export type Tag = { id: number; name: string; color: string | null }
export type TagWithCount = Tag & { project_count: number }
export type Team = { id: number; name: string; jira_projects: string[] }
export type TeamWithCount = Team & { project_count: number }
export type WorkflowVersion = 'v1' | 'v2'

export type MergeMethod = 'merge' | 'squash' | 'rebase'
export type QueuePr = {
  project_id: number
  project_name: string
  /** Every project tracking this repo; project_id/project_name is the one merges go through. */
  project_names: string[]
  repo: string
  teams: string[]
  number: number
  title: string
  url: string
  author: { login: string; bot: boolean } | null
  base: string
  head: string
  created_at: string
  head_sha: string
  /** null when pass-2 details weren't fetched (others' PRs you never took part in). */
  mergeable_state: string | null
  approved_by: string[]
  changes_requested_by: string[]
  unresolved_threads: number
  details_truncated: boolean
  release_flow: boolean
  allowed_methods: MergeMethod[]
  merge_disabled_reason: string | null
  details_error: boolean
  review_decision: 'approved' | 'changes_requested' | 'review_required' | null
  /** Newest comment/review by a human other than the PR author; null = nobody yet. */
  last_activity: { login: string; at: string; kind: 'comment' | 'review' } | null
  draft: boolean
  is_bot: boolean
  /** Head commit's combined checks; null = no checks or statuses. */
  ci_state: 'success' | 'failure' | 'pending' | 'error' | null
  additions: number | null
  deletions: number | null
  labels: string[]
  requested_reviewers: string[]
  requested_teams: string[]
}
export const QUEUE_SECTIONS = ['mine_ready', 'mine_action', 'mine_waiting', 'needs_review', 'reviewed', 'others'] as const
export type QueueSection = (typeof QUEUE_SECTIONS)[number]
export type PrQueue = Record<QueueSection, QueuePr[]> & {
  fetched_at: string
  me: string
  errors: { project_id: number; repo: string; error: string }[]
  truncated: { project_id: number; repo: string }[]
}

/** Dashboard surfaces a project can be shown on (see api/projects_scope.py). */
export const SURFACES = [
  { key: 'queue', flag: 'show_in_queue', label: 'PR Queue' },
  { key: 'deploys', flag: 'show_in_deploys', label: 'Deploys & pending changes' },
  { key: 'metrics', flag: 'show_in_metrics', label: 'Metrics' },
] as const
export type Surface = (typeof SURFACES)[number]['key']
type ShowIn = Record<(typeof SURFACES)[number]['flag'], boolean>

export type Project = ShowIn & {
  id: number
  repo: string
  name: string
  workflow_version: WorkflowVersion
  base_branch: string
  head_branch: string
  description: string | null
  deploy_environments: string[] | null
  archived: boolean
  starred: boolean
  created_at: string
  updated_at: string
  tags: Tag[]
  teams: Team[]
}

export type ProjectInput = ShowIn & {
  repo: string
  name?: string | null
  teams: string[]
  workflow_version: WorkflowVersion
  base_branch: string
  head_branch: string
  description: string | null
  deploy_environments: string[] | null
  tags: string[]
}

export type WorkflowPreset = {
  id: number
  environment: string
  version: WorkflowVersion
  workflow_file: string
  branch: string | null
  inputs: Record<string, string>
  description: string | null
  lock_branch: boolean
}

export type WorkflowPresetInput = Omit<WorkflowPreset, 'id'>

export type Deployment = {
  id: number
  project_id: number
  project_name: string
  repo: string
  environment: string
  workflow_file: string
  branch: string
  inputs: Record<string, string>
  status: string
  error: string | null
  run_id: number | null
  run_url: string | null
  triggered_by: string | null
  created_at: string
  started_at: string | null
  finished_at: string | null
}

export type Release = {
  id: number
  project_id: number
  tag: string
  name: string | null
  url: string | null
  published_at: string
}

export type DeployTarget = {
  environment: string
  preset_id: number
  workflow_file: string
  branch: string
  inputs: Record<string, string>
  description: string | null
  lock_branch: boolean
  last_deployment: Deployment | null
}

export type DeployOverviewRow = {
  project: Project
  latest_release: Release | null
  targets: DeployTarget[]
}

export type SyncRun = {
  id: number
  kind: string
  status: string
  started_at: string
  finished_at: string | null
  details: {
    months?: number
    /** Set when only one project was synced. */
    project_id?: number | null
    projects?: number
    added?: number
    lead_times?: number
    updated?: number
    errors?: Record<string, string>
  }
}

export const ACTIVE_STATUSES = new Set([
  'dispatching',
  'dispatched',
  'queued',
  'in_progress',
  'waiting',
  'requested',
  'pending',
])

/** API timestamps are UTC; SQLite drops the offset, so add it back before parsing. */
export function parseDate(value: string): Date {
  return new Date(/[zZ]|[+-]\d\d:\d\d$/.test(value) ? value : `${value}Z`)
}

export type MetricSummary = {
  deploys: number
  deploys_per_month: number
  tickets: number
  tickets_per_month: number
  failures: number
  change_failure_rate: number | null
  avg_lead_time_days: number | null
  median_lead_time_days: number | null
  lead_time_samples: number
}

export type MonthlyMetric = {
  month: string
  partial: boolean
  deploys: number
  tickets: number
  failures: number
  change_failure_rate: number | null
  avg_lead_time_days: number | null
  median_lead_time_days: number | null
}

export type Metrics = {
  months: number
  offset: number
  team: string | null
  project_id: number | null
  /** JIRA_URL, for ticket links; null when Jira isn't configured. */
  jira_url: string | null
  window_start: string
  /** First instant after the window (start of the month after it). */
  window_end: string
  generated_at: string
  projects: number
  summary: MetricSummary & { deploys_last_30_days: number; tickets_last_30_days: number }
  monthly: MonthlyMetric[]
  /** Per team (only when not filtered by team); a shared project's release counts for each team whose Jira keys appear in its commits. */
  monthly_by_team: Record<string, MonthlyMetric[]>
  teams: (MetricSummary & { team: string; projects: number })[]
  by_project: (MetricSummary & {
    project_id: number
    name: string
    repo: string
    teams: string[]
    starred: boolean
  })[]
}

export type ReleaseRow = {
  id: number
  project_id: number
  project_name: string
  tag: string
  name: string | null
  url: string | null
  released_at: string
  lead_time_days: number | null
  is_failed: boolean
  /** GitHub prerelease: listed, but not counted in any metric. */
  prerelease: boolean
  tickets: string[]
  /** Teams this release counts for (shared projects are split by commit Jira keys). */
  teams: string[]
}

export type BugSummary = {
  created: number
  resolved: number
  discarded: number
  net: number
  created_per_day: number
  resolved_per_day: number
  open: number
  median_days_to_resolve: number | null
  resolutions: Record<string, number>
}

export type BugDay = { date: string; created: number; resolved: number; discarded: number; open: number }

export type BugMetrics = {
  days: number
  team: string | null
  start: string
  end: string
  jira_projects: string[]
  issue_types: string[]
  not_fixed_resolutions: string[]
  synced_at: string | null
  summary: BugSummary
  daily: BugDay[]
  daily_by_team: Record<string, BugDay[]>
  teams: (BugSummary & { team: string; jira_projects: string[] })[]
  by_project: (BugSummary & { project: string })[]
}

export type PendingCommit = {
  sha: string
  message: string
  author: string | null
  date: string | null
  url: string | null
}

export type PendingCheck = {
  project_id: number
  name: string
  repo: string
  base: string
  head: string
  frontend: boolean
  starred: boolean
  ahead_by: number | null
  behind_by?: number
  compare_url?: string | null
  commits: PendingCommit[]
  open_pr_url: string | null
  open_pr: OpenPr | null
  error: string | null
}

export type PrStatus = {
  number: number
  url: string | null
  title: string | null
  state: 'open' | 'closed' | 'merged'
  draft: boolean
  base: string | null
  head: string | null
  head_sha: string
  mergeable: boolean | null
  mergeable_state: string | null
  approved: boolean
  approved_by: string[]
  changes_requested_by: string[]
}

/** The open PR found by a pending check; `error` set when its reviews couldn't be read. */
export type OpenPr = (PrStatus & { error: null }) | { number: number; url: string | null; error: string }

export type PullRequestResult = {
  project_id: number
  name: string
  repo: string
  base: string
  head: string
  status: 'created' | 'exists' | 'no_changes' | 'error'
  url: string | null
  error: string | null
  ahead_by: number | null
}

export type PullRequestsResponse = {
  results: PullRequestResult[]
  slack: { requested: boolean; configured: boolean; sent: { audience: string; ok: boolean }[] }
}

export type BumpKind = 'major' | 'minor' | 'patch'

export type ReleasePlan = {
  project_id: number
  repo: string
  workflow_version: WorkflowVersion
  managed_by_workflow: boolean
  current: string | null
  current_url: string | null
  current_date: string | null
  parseable: boolean
  candidates: Partial<Record<BumpKind, string>>
  target: string
  unreleased_commits: number | null
}

export type CreatedRelease = {
  recorded: boolean
  tag: string
  previous: string | null
  url: string | null
  draft: boolean
  prerelease: boolean
  target: string
}

export type MetricsFilters = { team?: string | null; project_id?: number | null }

function metricsQuery(months: number, offset: number, { team, project_id }: MetricsFilters) {
  const q = new URLSearchParams({ months: String(months), offset: String(offset) })
  if (team) q.set('team', team)
  if (project_id != null) q.set('project_id', String(project_id))
  return q
}

function bugsQuery(start: string, end: string, team: string | null) {
  const q = new URLSearchParams({ start, end })
  if (team) q.set('team', team)
  return q
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`/api${path}`, {
    headers: { 'Content-Type': 'application/json' },
    ...init,
  })
  if (!res.ok) {
    const body = await res.json().catch(() => ({}))
    const detail = Array.isArray(body.detail)
      ? body.detail.map((d: { msg: string }) => d.msg).join(', ')
      : body.detail
    throw new Error(detail ?? `${res.status} ${res.statusText}`)
  }
  return res.status === 204 ? (undefined as T) : res.json()
}

const json = (method: string, body: unknown): RequestInit => ({
  method,
  body: JSON.stringify(body),
})

export const api = {
  /** `surface` limits the list to projects shown there (never archived ones). */
  projects: (includeArchived = false, surface?: Surface) => {
    const params = new URLSearchParams()
    if (includeArchived) params.set('include_archived', 'true')
    if (surface) params.set('surface', surface)
    const qs = params.toString()
    return request<Project[]>(`/projects${qs ? `?${qs}` : ''}`)
  },
  createProject: (data: ProjectInput) => request<Project>('/projects', json('POST', data)),
  updateProject: (id: number, data: Partial<ProjectInput> & { archived?: boolean; starred?: boolean }) =>
    request<Project>(`/projects/${id}`, json('PATCH', data)),
  deleteProject: (id: number) => request<void>(`/projects/${id}`, { method: 'DELETE' }),

  teams: () => request<TeamWithCount[]>('/teams'),
  createTeam: (name: string) => request<Team>('/teams', json('POST', { name })),
  renameTeam: (id: number, name: string) => request<Team>(`/teams/${id}`, json('PATCH', { name })),
  setTeamJiraProjects: (id: number, jira_projects: string[]) =>
    request<Team>(`/teams/${id}`, json('PATCH', { jira_projects })),
  deleteTeam: (id: number) => request<void>(`/teams/${id}`, { method: 'DELETE' }),

  tags: () => request<TagWithCount[]>('/tags'),
  createTag: (data: { name: string; color?: string | null }) =>
    request<Tag>('/tags', json('POST', data)),
  updateTag: (id: number, data: { name?: string; color?: string | null }) =>
    request<Tag>(`/tags/${id}`, json('PATCH', data)),
  deleteTag: (id: number) => request<void>(`/tags/${id}`, { method: 'DELETE' }),

  workflowPresets: () => request<WorkflowPreset[]>('/workflow-presets'),
  createPreset: (data: WorkflowPresetInput) =>
    request<WorkflowPreset>('/workflow-presets', json('POST', data)),
  updatePreset: (id: number, data: Partial<WorkflowPresetInput>) =>
    request<WorkflowPreset>(`/workflow-presets/${id}`, json('PATCH', data)),
  deletePreset: (id: number) => request<void>(`/workflow-presets/${id}`, { method: 'DELETE' }),

  status: () => request<{ github: boolean; slack: boolean; jira: boolean }>('/status'),
  nextVersion: (projectId: number, target?: string | null) =>
    request<ReleasePlan>(
      `/projects/${projectId}/next-version${target ? `?target=${encodeURIComponent(target)}` : ''}`,
    ),
  createRelease: (
    projectId: number,
    data: {
      bump?: BumpKind | null
      version?: string | null
      expected_current: string | null
      target: string
      name?: string | null
      draft: boolean
      prerelease: boolean
    },
  ) => request<CreatedRelease>(`/projects/${projectId}/releases`, json('POST', data)),
  checkPending: (data: { project_ids?: number[] | null; base?: string | null; head?: string | null } = {}) =>
    request<PendingCheck[]>('/pending', json('POST', data)),
  createPullRequests: (data: {
    targets: { project_id: number; base: string; head: string }[]
    notify_slack: boolean
  }) => request<PullRequestsResponse>('/pull-requests', json('POST', data)),
  pullRequestStatus: (projectId: number, number: number) =>
    request<PrStatus>(`/projects/${projectId}/pulls/${number}`),
  mergePullRequest: (projectId: number, number: number, sha: string, method: MergeMethod = 'merge') =>
    request<{ merged: boolean; sha: string | null; url: string | null; number: number }>(
      `/projects/${projectId}/pulls/${number}/merge`,
      json('POST', { sha, method }),
    ),
  prQueue: (refresh = false) => request<PrQueue>(`/pr-queue${refresh ? '?refresh=1' : ''}`),
  deployOverview: () => request<DeployOverviewRow[]>('/deploys/overview'),
  deployments: (limit = 50, filters: { project_id?: number | null; environment?: string | null } = {}) => {
    const q = new URLSearchParams({ limit: String(limit) })
    if (filters.project_id != null) q.set('project_id', String(filters.project_id))
    if (filters.environment) q.set('environment', filters.environment)
    return request<Deployment[]>(`/deployments?${q}`)
  },
  deploy: (data: { project_id: number; environment: string; branch?: string | null }) =>
    request<Deployment>('/deployments', json('POST', data)),
  dismissDeployment: (id: number) =>
    request<Deployment>(`/deployments/${id}/dismiss`, { method: 'POST' }),
  refreshDeployment: (id: number) =>
    request<Deployment>(`/deployments/${id}/refresh`, { method: 'POST' }),
  syncReleases: (months = 6) =>
    request<SyncRun>(`/releases/sync?months=${months}`, { method: 'POST' }),
  metrics: (months: number, offset = 0, filters: MetricsFilters = {}) =>
    request<Metrics>(`/metrics?${metricsQuery(months, offset, filters)}`),
  releases: (months: number, offset = 0, filters: MetricsFilters & { limit?: number; skip?: number } = {}) => {
    const q = metricsQuery(months, offset, filters)
    q.set('limit', String(filters.limit ?? 50))
    if (filters.skip) q.set('skip', String(filters.skip))
    return request<ReleaseRow[]>(`/releases?${q}`)
  },
  latestReleaseSync: () => request<SyncRun | null>('/releases/sync/latest'),
  lastFullReleaseSync: () => request<SyncRun | null>('/releases/sync/last-full'),
  /** Calendar window in UTC days, `YYYY-MM-DD`; the server caps `end` at today. */
  bugs: (start: string, end: string, team: string | null = null) =>
    request<BugMetrics>(`/bugs?${bugsQuery(start, end, team)}`),
  bugsCsvUrl: (start: string, end: string, team: string | null = null) =>
    `/api/bugs/daily.csv?${bugsQuery(start, end, team)}`,
  syncBugs: (days = 365) => request<SyncRun>(`/bugs/sync?days=${days}`, { method: 'POST' }),
  latestBugSync: () => request<SyncRun | null>('/bugs/sync/latest'),
}
