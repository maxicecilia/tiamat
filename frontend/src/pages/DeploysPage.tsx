import { useMutation, useQueries, useQuery, useQueryClient } from '@tanstack/react-query'
import { ChevronDown, ChevronRight, GitPullRequest, Plus, RefreshCw, Rocket, Star, Tag, TriangleAlert } from 'lucide-react'
import { useMemo, useState } from 'react'
import { toast } from 'sonner'
import { Avatar } from '@/components/Avatar'
import { CreatePrsDialog } from '@/components/CreatePrsDialog'
import { DeployDialog } from '@/components/DeployDialog'
import { DeployStatus } from '@/components/DeployStatus'
import { PendingChanges } from '@/components/PendingChanges'
import { ReleaseDialog } from '@/components/ReleaseDialog'
import { StarButton, StarredFilter } from '@/components/StarButton'
import { useReleaseSync } from '@/hooks/useReleaseSync'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Skeleton } from '@/components/ui/skeleton'
import { ACTIVE_STATUSES, api, type DeployOverviewRow, type DeployTarget, type PendingCheck, type Project } from '@/lib/api'
import { formatDateTime, timeAgo } from '@/lib/time'
import { cn } from '@/lib/utils'

const ownPendingKey = (p: Project) => ['pending', p.id, p.base_branch, p.head_branch]

const OTHERS_COLLAPSED_KEY = 'tiamat.deploys.othersCollapsed'

const ENV_ORDER: Record<string, number> = { dev: 0, staging: 1, demo: 2, prod: 3 }
const envSort = (a: string, b: string) =>
  (ENV_ORDER[a] ?? 1.5) - (ENV_ORDER[b] ?? 1.5) || a.localeCompare(b)

export default function DeploysPage() {
  const qc = useQueryClient()
  const { data: status } = useQuery({ queryKey: ['status'], queryFn: api.status })
  const overview = useQuery({
    queryKey: ['deploys', 'overview'],
    queryFn: api.deployOverview,
    // Poll quickly while something is running, slowly otherwise.
    refetchInterval: (q) =>
      q.state.data?.some((r) => r.targets.some((t) => t.last_deployment && ACTIVE_STATUSES.has(t.last_deployment.status)))
        ? 4000
        : 30000,
  })
  const releaseSync = useReleaseSync()

  const [search, setSearch] = useState('')
  const [team, setTeam] = useState<string | null>(null)
  const [starredOnly, setStarredOnly] = useState(false)
  const [dialog, setDialog] = useState<{ project: Project; target: DeployTarget; key: number } | null>(null)
  const [dialogOpen, setDialogOpen] = useState(false)
  const [releaseFor, setReleaseFor] = useState<{ project: Project; key: number } | null>(null)
  const [releaseOpen, setReleaseOpen] = useState(false)
  const [expanded, setExpanded] = useState<Set<number>>(new Set())
  const [othersCollapsed, setOthersCollapsed] = useState(() => localStorage.getItem(OTHERS_COLLAPSED_KEY) === '1')
  const toggleOthers = () =>
    setOthersCollapsed((c) => {
      localStorage.setItem(OTHERS_COLLAPSED_KEY, c ? '0' : '1')
      return !c
    })
  const [prRows, setPrRows] = useState<{ rows: PendingCheck[]; key: number } | null>(null)
  const [prOpen, setPrOpen] = useState(false)


  const rows = useMemo(() => overview.data ?? [], [overview.data])
  const teams = useMemo(
    () => [...new Set(rows.flatMap((r) => r.project.teams.map((t) => t.name)))].sort(),
    [rows],
  )
  const activeTeam = team && teams.includes(team) ? team : null
  const filtered = useMemo(() => {
    const q = search.toLowerCase()
    return rows.filter(
      (r) =>
        (!starredOnly || r.project.starred) &&
        (!activeTeam || r.project.teams.some((t) => t.name === activeTeam)) &&
        (!q || r.project.repo.toLowerCase().includes(q) || r.project.name.toLowerCase().includes(q)),
    )
  }, [rows, search, activeTeam, starredOnly])

  // Pending commits on each project's own branches (like `check`). Only starred projects
  // are compared on GitHub as the page opens; the rest wait for a refresh.
  const githubReady = status?.github === true
  const ownChecks = useQueries({
    queries: rows.map(({ project: p }) => ({
      queryKey: ownPendingKey(p),
      queryFn: async () =>
        (await api.checkPending({ project_ids: [p.id], base: p.base_branch, head: p.head_branch }))[0],
      enabled: githubReady && p.starred,
      staleTime: 60_000,
    })),
  })
  const pendingBy = new Map(rows.map((r, i) => [r.project.id, ownChecks[i]]))
  const unchecked = filtered.filter((r) => !r.project.starred)
  const checkRest = useMutation({
    // One request for all of them; each result lands in that project's own query.
    mutationFn: (projects: Project[]) => api.checkPending({ project_ids: projects.map((p) => p.id) }),
    onSuccess: (results, projects) => {
      for (const r of results) {
        const p = projects.find((x) => x.id === r.project_id)
        if (p) qc.setQueryData(ownPendingKey(p), r)
      }
    },
    onError: (e) => toast.error(`Could not check branches: ${e.message}`),
  })

  const creatable = filtered
    .map((r) => pendingBy.get(r.project.id)?.data)
    .filter((c): c is PendingCheck => !!c && !c.error && !!c.ahead_by && !c.open_pr_url)
  const openPrs = (rows: PendingCheck[]) => {
    setPrRows({ rows, key: Date.now() })
    setPrOpen(true)
  }
  const toggleRow = (id: number) =>
    setExpanded((s) => {
      const next = new Set(s)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })

  const openDeploy = (project: Project, target: DeployTarget) => {
    setDialog({ project, target, key: Date.now() })
    setDialogOpen(true)
  }

  const starred = filtered.filter((r) => r.project.starred)
  const others = starredOnly ? [] : filtered.filter((r) => !r.project.starred)
  // Collapsing only hides; a search, or having nothing starred, always shows the rest.
  const othersForced = search.trim() !== '' || starred.length === 0
  const othersShown = othersForced || !othersCollapsed

  const renderCard = ({ project, latest_release, targets }: DeployOverviewRow) => {
    const isOpen = expanded.has(project.id)
    const own = pendingBy.get(project.id)
    const check = own?.data
    const checking = !!own?.isFetching || (checkRest.isPending && !project.starred)
    const byEnv = [...targets].sort((a, b) => envSort(a.environment, b.environment))
    return (
      <div key={project.id} className="rounded-xl border bg-card p-4 text-card-foreground shadow-xs">
        <div className="flex items-start gap-3">
          <StarButton projectId={project.id} name={project.name} starred={project.starred} />
          <div className="min-w-0 flex-1">
            <div className="font-semibold">{project.name}</div>
            <p className="text-xs text-muted-foreground">
              <code className="font-mono">{project.repo}</code> · <code className="font-mono">{project.base_branch}</code> ←{' '}
              <code className="font-mono">{project.head_branch}</code>
            </p>
          </div>
          <div className="flex shrink-0 items-center gap-1">
            {latest_release ? (
              <a
                href={latest_release.url ?? undefined}
                target="_blank"
                rel="noreferrer"
                title={formatDateTime(latest_release.published_at)}
                className="inline-flex items-center gap-1.5 rounded-full bg-muted/60 px-2.5 py-0.5 text-xs hover:underline"
              >
                <Tag className="size-3" aria-hidden />
                <span className="font-mono">{latest_release.tag}</span>
                <span className="text-muted-foreground">{timeAgo(latest_release.published_at)}</span>
              </a>
            ) : (
              <span className="rounded-full bg-muted/60 px-2.5 py-0.5 text-xs text-muted-foreground">No releases</span>
            )}
            {project.workflow_version === 'v1' && (
              <Button
                size="icon-xs"
                variant="ghost"
                title="New release (bump)"
                aria-label={`New release for ${project.name}`}
                disabled={status?.github === false}
                onClick={() => {
                  setReleaseFor({ project, key: Date.now() })
                  setReleaseOpen(true)
                }}
              >
                <Plus />
              </Button>
            )}
          </div>
        </div>

        <div className="mt-3 flex flex-wrap gap-x-8 gap-y-3 border-t border-dashed pt-3 text-xs">
          {byEnv.map((target) => {
            const env = target.environment
            const last = target.last_deployment
            const running = !!last && ACTIVE_STATUSES.has(last.status)
            const state = last && <DeployStatus status={last.status} at={last.created_at} />
            return (
              <div key={env} className="flex flex-col gap-1">
                <span className="text-[11px] tracking-wide text-muted-foreground uppercase">{env}</span>
                <span className="flex min-h-6 items-center gap-2">
                  {last ? (
                    <>
                      {last.triggered_by && <Avatar login={last.triggered_by} size={18} />}
                      {last.run_url ? (
                        <a href={last.run_url} target="_blank" rel="noreferrer" className="hover:underline" title={formatDateTime(last.created_at)}>
                          {state}
                        </a>
                      ) : (
                        state
                      )}
                      <span className="text-muted-foreground">{timeAgo(last.created_at)}</span>
                    </>
                  ) : (
                    <span className="text-muted-foreground">Never deployed</span>
                  )}
                  <Button
                    size="xs"
                    variant="outline"
                    disabled={running || status?.github === false}
                    onClick={() => openDeploy(project, target)}
                    aria-label={`Deploy ${project.name} to ${env}`}
                  >
                    <Rocket />
                    Deploy
                  </Button>
                </span>
              </div>
            )
          })}
          {byEnv.length === 0 && <span className="text-muted-foreground">No deploy environments set up.</span>}
          <div className="flex flex-col gap-1">
            <span className="text-[11px] tracking-wide text-muted-foreground uppercase">Teams</span>
            <span className="flex min-h-6 flex-wrap items-center gap-1.5">
              {project.teams.map((t) => (
                <Badge key={t.id} variant="outline">
                  {t.name}
                </Badge>
              ))}
              {project.teams.length === 0 && <span className="text-muted-foreground">—</span>}
            </span>
          </div>
        </div>

        <div
          className={cn(
            'mt-3 flex items-center gap-2 rounded-lg px-3 py-2 text-xs',
            check?.ahead_by ? 'bg-amber-500/10 text-amber-700 dark:text-amber-300' : 'bg-muted/60',
          )}
        >
          <button
            aria-expanded={isOpen}
            aria-label={`${isOpen ? 'Hide' : 'Show'} pending changes for ${project.name}`}
            onClick={() => toggleRow(project.id)}
            className="flex items-center gap-1.5 rounded-md hover:underline"
            title={check?.error ?? `${project.base_branch} ← ${project.head_branch}`}
          >
            {isOpen ? <ChevronDown className="size-3.5" /> : <ChevronRight className="size-3.5" />}
            {checking && !check ? (
              <span className="text-muted-foreground">Checking for unreleased commits…</span>
            ) : check?.error ? (
              <span className="text-destructive">Can't compare branches</span>
            ) : check?.ahead_by ? (
              <span>
                <span className="font-semibold tabular-nums">
                  {check.ahead_by} commit{check.ahead_by === 1 ? '' : 's'}
                </span>{' '}
                waiting to be released
              </span>
            ) : check ? (
              <span className="text-muted-foreground">Up to date, nothing waiting to be released</span>
            ) : (
              <span className="text-muted-foreground">Unreleased commits not checked yet</span>
            )}
          </button>
          <Button
            size="icon-xs"
            variant="ghost"
            aria-label={`Check pending changes for ${project.name}`}
            title={check ? 'Check again' : 'Check now'}
            disabled={!githubReady || checking}
            onClick={() => own?.refetch()}
            className="text-muted-foreground"
          >
            <RefreshCw className={cn(checking && 'animate-spin')} />
          </Button>
          {check?.open_pr_url && (
            <a
              href={check.open_pr_url}
              target="_blank"
              rel="noreferrer"
              className="ml-auto inline-flex items-center gap-1 text-muted-foreground hover:text-foreground hover:underline"
            >
              <GitPullRequest className="size-3.5" aria-hidden /> Release PR open
            </a>
          )}
        </div>
        {isOpen && (
          <div className="mt-3 rounded-lg border p-3">
            <PendingChanges project={project} githubReady={githubReady} onCreatePr={(row) => openPrs([row])} />
          </div>
        )}
      </div>
    )
  }

  return (
    <div className="flex flex-col gap-6">
      <header className="flex items-end justify-between gap-4">
        <div>
          <h2 className="text-lg font-semibold">Environments</h2>
          <p className="text-sm text-muted-foreground">
            Trigger deploy workflows and follow their runs, and see what's waiting to be released. Open a project to
            compare its branches and create the release PR.
          </p>
        </div>
        <div className="flex items-center gap-3">
          {releaseSync.latest?.finished_at && (
            <span className="text-xs text-muted-foreground" title={formatDateTime(releaseSync.latest.finished_at)}>
              Releases updated {timeAgo(releaseSync.latest.finished_at)}
            </span>
          )}
          <Button
            variant="outline"
            onClick={() => checkRest.mutate(unchecked.map((r) => r.project))}
            disabled={!githubReady || checkRest.isPending || unchecked.length === 0}
            title="Compare branches on GitHub for the listed projects that aren't starred (starred ones are checked automatically)"
          >
            <RefreshCw className={cn(checkRest.isPending && 'animate-spin')} />
            {checkRest.isPending ? 'Checking…' : `Check the rest (${unchecked.length})`}
          </Button>
          <Button
            variant="outline"
            onClick={() => openPrs(creatable)}
            disabled={creatable.length === 0}
            title="Open release PRs for every listed project with pending commits on its own branches"
          >
            <GitPullRequest />
            Create PRs{creatable.length ? ` (${creatable.length})` : ''}
          </Button>
          <Button
            variant="outline"
            onClick={() => releaseSync.start()}
            disabled={releaseSync.running || status?.github === false}
          >
            <RefreshCw className={cn(releaseSync.running && 'animate-spin')} />
            {releaseSync.running ? 'Refreshing…' : 'Refresh releases'}
          </Button>
        </div>
      </header>

      {status?.github === false && (
        <div className="flex gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-700 dark:text-amber-300">
          <TriangleAlert className="mt-0.5 size-4 shrink-0" aria-hidden />
          <span>
            <code>GITHUB_TOKEN</code> is not set, so deploys and release refreshes are disabled. Add it to{' '}
            <code>.env</code> and restart Tiamat.
          </span>
        </div>
      )}

      <div className="flex flex-wrap items-center gap-3">
        <div className="mr-auto flex flex-wrap gap-1">
          <StarredFilter active={starredOnly} onChange={setStarredOnly} />
          {[null, ...teams].map((t) => (
            <button
              key={t ?? 'all'}
              aria-pressed={activeTeam === t}
              onClick={() => setTeam(t)}
              className={cn(
                'rounded-full border px-3 py-0.5 text-xs',
                activeTeam === t ? 'bg-primary text-primary-foreground' : 'hover:bg-muted',
              )}
            >
              {t ?? 'all'}
            </button>
          ))}
        </div>
        <Input placeholder="Search projects…" value={search} onChange={(e) => setSearch(e.target.value)} className="w-48" />
      </div>

      {overview.error ? (
        <p className="text-sm text-destructive">Could not load deploys: {overview.error.message}</p>
      ) : (
        <div className="flex flex-col gap-3">
          {overview.isLoading && Array.from({ length: 4 }, (_, i) => <Skeleton key={i} className="h-40 w-full rounded-xl" />)}
          {starred.length > 0 && (
            <section className="flex flex-col gap-3">
              <h3 className="mt-2 flex items-center gap-1.5 text-sm font-semibold text-muted-foreground">
                <Star className="size-3.5 fill-amber-400 text-amber-400" aria-hidden />
                Starred <span className="font-normal">({starred.length})</span>
              </h3>
              {starred.map(renderCard)}
            </section>
          )}
          {others.length > 0 && (
            <section className="flex flex-col gap-3">
              <button
                aria-expanded={othersShown}
                onClick={toggleOthers}
                disabled={othersForced}
                title={othersForced ? 'Shown while searching or when nothing is starred' : undefined}
                className="mt-2 flex w-fit items-center gap-1.5 rounded-md text-sm font-semibold text-muted-foreground hover:text-foreground disabled:hover:text-muted-foreground"
              >
                {othersShown ? <ChevronDown className="size-4" aria-hidden /> : <ChevronRight className="size-4" aria-hidden />}
                Other projects <span className="font-normal">({others.length})</span>
              </button>
              {othersShown && others.map(renderCard)}
            </section>
          )}
          {!overview.isLoading && filtered.length === 0 && (
            <p className="rounded-xl border border-dashed p-4 text-center text-sm text-muted-foreground">No projects match.</p>
          )}
        </div>
      )}

      {prRows && (
        <CreatePrsDialog
          key={prRows.key}
          open={prOpen}
          onOpenChange={setPrOpen}
          rows={prRows.rows}
          slackConfigured={status?.slack === true}
          onDone={() => {}}
        />
      )}
      {releaseFor && (
        <ReleaseDialog
          key={releaseFor.key}
          open={releaseOpen}
          onOpenChange={setReleaseOpen}
          project={releaseFor.project}
        />
      )}
      {dialog && (
        <DeployDialog
          key={dialog.key}
          open={dialogOpen}
          onOpenChange={setDialogOpen}
          project={dialog.project}
          target={dialog.target}
        />
      )}
    </div>
  )
}
