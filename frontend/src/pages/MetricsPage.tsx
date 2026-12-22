import { useInfiniteQuery, useQuery } from '@tanstack/react-query'
import { ArrowDown, ArrowUp, CircleCheck, CircleX, Download, Info, RefreshCw, TriangleAlert, X } from 'lucide-react'
import { useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { BugsSection } from '@/components/BugsSection'
import { SyncFailedNote } from '@/components/SyncFailedNote'
import { TeamChart, type TeamPoint } from '@/components/charts/TeamChart'
import { Button } from '@/components/ui/button'
import { Card, CardAction, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Skeleton } from '@/components/ui/skeleton'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { useReleaseSync } from '@/hooks/useReleaseSync'
import { useTeamColors } from '@/hooks/useTeamColors'
import { api, type Metrics, type MonthlyMetric, parseDate, type ReleaseRow } from '@/lib/api'
import { formatDateTime, timeAgo } from '@/lib/time'
import { cn } from '@/lib/utils'

/**
 * One range drives the whole page. Every range is whole calendar months (UTC): `offset`
 * skips back from the current month, so "Last month" is the previous full month.
 */
const RANGES = [
  { id: 'this-month', label: 'This month', months: 1, offset: 0 },
  { id: 'last-month', label: 'Last month', months: 1, offset: 1 },
  { id: '3m', label: '3 months', months: 3, offset: 0 },
  { id: '6m', label: '6 months', months: 6, offset: 0 },
  { id: '12m', label: '12 months', months: 12, offset: 0 },
  { id: '24m', label: '24 months', months: 24, offset: 0 },
] as const
type Range = (typeof RANGES)[number]
const DEFAULT_RANGE = RANGES[1]
const RELEASES_PAGE = 50
const ALL = '*'
const OVERALL_COLOR = 'var(--foreground)'

/** The range as UTC days, `YYYY-MM-DD`, first and last day inclusive (the server caps at today). */
function rangeDays({ months, offset }: Range) {
  const now = new Date()
  const y = now.getUTCFullYear()
  const m = now.getUTCMonth() - offset
  const day = (d: Date) => d.toISOString().slice(0, 10)
  return { start: day(new Date(Date.UTC(y, m - months + 1, 1))), end: day(new Date(Date.UTC(y, m + 1, 0))) }
}

/** Whole months between `month` ("YYYY-MM") and the current UTC month: the API's `offset` for it. */
function monthsBack(month: string) {
  const now = new Date()
  const [y, m] = month.split('-').map(Number)
  return now.getUTCFullYear() * 12 + now.getUTCMonth() - (y * 12 + m - 1)
}

const fmt = {
  count: (v: number) => (Number.isInteger(v) ? String(v) : v.toFixed(1)),
  perMonth: (v: number) => v.toFixed(1),
  pct: (v: number) => (v > 0 && v < 10 ? `${v.toFixed(1)}%` : `${Math.round(v)}%`),
  axisPct: (v: number) => `${Math.round(v)}%`,
  axisDays: (v: number) => `${Math.round(v)}d`,
  days: (v: number) => (v < 10 ? `${v.toFixed(1)}d` : `${Math.round(v)}d`),
}

const orDash = (v: number | null | undefined, f: (v: number) => string) => (v == null ? '—' : f(v))

const monthDate = (month: string) => new Date(`${month}-01T00:00:00Z`)
const longMonth = (month: string) =>
  monthDate(month).toLocaleDateString(undefined, { month: 'long', year: 'numeric', timeZone: 'UTC' })
const shortDay = (d: Date) => d.toLocaleDateString(undefined, { month: 'short', day: 'numeric', timeZone: 'UTC' })

/** "Oct 1 – Oct 31" for a past window, "since Nov 1" for one that runs to now. */
function windowLabel(m: Metrics) {
  const start = parseDate(m.window_start)
  const end = parseDate(m.window_end)
  if (end > new Date()) return `since ${shortDay(start)}`
  return `${shortDay(start)} – ${shortDay(new Date(end.getTime() - 86_400_000))}`
}

/**
 * Each month as one x position. The overall series comes from `monthly`, the same data as the
 * tiles, so projects without a team count; per-team series are added when no team is selected.
 */
function seriesPoints(m: Metrics, overall: string, key: keyof MonthlyMetric): TeamPoint[] {
  return m.monthly.map((row, i) => ({
    key: row.month,
    label: monthDate(row.month).toLocaleDateString(undefined, { month: 'short', timeZone: 'UTC' }),
    longLabel: longMonth(row.month),
    partial: row.partial,
    values: {
      [overall]: row[key] as number | null,
      ...Object.fromEntries(
        Object.entries(m.monthly_by_team).map(([team, rows]) => [team, rows[i]?.[key] as number | null]),
      ),
    },
  }))
}

function downloadCsv(rows: ReleaseRow[]) {
  const header = ['released_at', 'project', 'tag', 'name', 'url', 'teams', 'lead_time_days', 'failed', 'prerelease', 'tickets']
  const cell = (v: unknown) => {
    const s = v == null ? '' : String(v)
    return /[",\n]/.test(s) ? `"${s.replaceAll('"', '""')}"` : s
  }
  const lines = rows.map((r) =>
    [r.released_at, r.project_name, r.tag, r.name, r.url, r.teams.join(' '), r.lead_time_days, r.is_failed, r.prerelease, r.tickets.join(' ')]
      .map(cell)
      .join(','),
  )
  const url = URL.createObjectURL(new Blob([[header.join(','), ...lines].join('\n')], { type: 'text/csv' }))
  const a = document.createElement('a')
  a.href = url
  a.download = 'releases.csv'
  a.click()
  URL.revokeObjectURL(url)
}

export default function MetricsPage() {
  const [params, setParams] = useSearchParams()
  const setParam = (key: string, value: string | null) =>
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev)
        if (value) next.set(key, value)
        else next.delete(key)
        // A month picked on a chart belongs to the old window/filters.
        if (key !== 'month') next.delete('month')
        return next
      },
      { replace: true },
    )
  const range = RANGES.find((r) => r.id === params.get('range')) ?? DEFAULT_RANGE
  const { months, offset } = range
  const team = params.get('team') || null
  const projectParam = Number(params.get('project'))
  const projectId = Number.isInteger(projectParam) && projectParam > 0 ? projectParam : null

  const { data: status } = useQuery({ queryKey: ['status'], queryFn: api.status })
  const { data: teamList } = useQuery({ queryKey: ['teams'], queryFn: api.teams })
  const { data: projectList } = useQuery({
    queryKey: ['projects', { archived: false, surface: 'metrics' }],
    queryFn: () => api.projects(false, 'metrics'),
  })
  const filters = { team, project_id: projectId }
  const metrics = useQuery({
    queryKey: ['metrics', months, offset, team, projectId],
    queryFn: () => api.metrics(months, offset, filters),
  })
  const m = metrics.data
  const monthParam = params.get('month')
  const month = m && monthParam && m.monthly.some((r) => r.month === monthParam) ? monthParam : null
  const releaseWindow = month ? { months: 1, offset: monthsBack(month) } : { months, offset }
  const releases = useInfiniteQuery({
    queryKey: ['metrics', 'releases', releaseWindow.months, releaseWindow.offset, team, projectId],
    queryFn: ({ pageParam }) =>
      api.releases(releaseWindow.months, releaseWindow.offset, { ...filters, limit: RELEASES_PAGE, skip: pageParam }),
    initialPageParam: 0,
    getNextPageParam: (last, pages) => (last.length < RELEASES_PAGE ? undefined : pages.length * RELEASES_PAGE),
  })
  const sync = useReleaseSync()

  const s = m?.summary
  const projectName = projectList?.find((p) => p.id === projectId)?.name
  const overall = team ?? projectName ?? 'All projects'
  const teams = m ? Object.keys(m.monthly_by_team) : []
  const series = [overall, ...teams.filter((t) => t !== overall)]
  const colors = team ? undefined : { [overall]: OVERALL_COLOR }
  const noLeadTimes = !!s && s.deploys > 0 && s.lead_time_samples === 0
  const syncedMonths = sync.synced?.details.months
  const period = m ? windowLabel(m) : ''
  const chart = (key: keyof MonthlyMetric, props: Omit<Parameters<typeof TeamChart>[0], 'points' | 'teams'>) =>
    m ? (
      <TeamChart
        points={seriesPoints(m, overall, key)}
        teams={series}
        colors={colors}
        onSelect={(k) => setParam('month', k === month ? null : k)}
        {...props}
      />
    ) : (
      <Skeleton className="h-[248px]" />
    )

  return (
    <div className="mx-auto flex max-w-7xl flex-col gap-6">
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold">Metrics</h1>
          <p className="text-sm text-muted-foreground">
            DORA-style metrics from GitHub releases, using the same rules as <code>stats</code>, split by team.
          </p>
        </div>
        <div className="flex items-center gap-3">
          {sync.synced?.finished_at && (
            <span className="text-xs text-muted-foreground" title={formatDateTime(sync.synced.finished_at)}>
              Data updated {timeAgo(sync.synced.finished_at)}
            </span>
          )}
          <Button
            variant="outline"
            onClick={() => sync.start(Math.max(months + offset, 6))}
            disabled={sync.running || status?.github === false}
          >
            <RefreshCw className={cn(sync.running && 'animate-spin')} />
            {sync.running ? 'Refreshing…' : 'Refresh data'}
          </Button>
        </div>
      </header>

      {/* These set the window and scope for releases and bugs alike. */}
      <div className="flex flex-wrap items-center gap-3">
        <div role="group" aria-label="Time range" className="flex rounded-md border p-0.5">
          {RANGES.map((r) => (
            <button
              key={r.id}
              aria-pressed={range === r}
              onClick={() => setParam('range', r === DEFAULT_RANGE ? null : r.id)}
              className={cn(
                'rounded-sm px-3 py-1 text-xs',
                range === r ? 'bg-primary text-primary-foreground' : 'text-muted-foreground hover:text-foreground',
              )}
            >
              {r.label}
            </button>
          ))}
        </div>
        <Select value={team ?? ALL} onValueChange={(v) => setParam('team', v === ALL ? null : (v as string))}>
          <SelectTrigger className="w-40" aria-label="Team">
            <SelectValue>{team ?? 'All teams'}</SelectValue>
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={ALL}>All teams</SelectItem>
            {(teamList ?? []).map((t) => (
              <SelectItem key={t.id} value={t.name}>
                {t.name}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Select
          value={projectId === null ? ALL : String(projectId)}
          onValueChange={(v) => setParam('project', v === ALL ? null : (v as string))}
        >
          <SelectTrigger className="w-48" aria-label="Project">
            <SelectValue>{projectId === null ? 'All projects' : (projectName ?? `Project ${projectId}`)}</SelectValue>
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={ALL}>All projects</SelectItem>
            {(projectList ?? []).map((p) => (
              <SelectItem key={p.id} value={String(p.id)}>
                {p.name}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        {m && (
          <span className="text-xs text-muted-foreground">
            {period} · {m.projects} {m.projects === 1 ? 'project' : 'projects'}
          </span>
        )}
      </div>

      <SyncFailedNote run={sync.latest} label="Last release refresh" />

      {(noLeadTimes || (syncedMonths !== undefined && syncedMonths < months + offset)) && (
        <div className="flex gap-2 rounded-lg border bg-muted/40 p-3 text-sm text-muted-foreground">
          <Info className="mt-0.5 size-4 shrink-0" aria-hidden />
          <span>
            {noLeadTimes
              ? 'Lead times are not computed yet. '
              : `Release data was last fetched for ${syncedMonths} months. `}
            Use <strong className="text-foreground">Refresh data</strong> to fetch releases and lead times for this
            range.
          </span>
        </div>
      )}

      {metrics.isError ? (
        <Card>
          <CardContent className="flex flex-wrap items-center gap-3 text-sm">
            <TriangleAlert className="size-4 shrink-0 text-destructive" aria-hidden />
            <span className="text-destructive">Could not load metrics: {metrics.error.message}</span>
            <Button variant="outline" size="sm" className="ml-auto" onClick={() => metrics.refetch()} disabled={metrics.isFetching}>
              <RefreshCw className={cn(metrics.isFetching && 'animate-spin')} />
              Retry
            </Button>
          </CardContent>
        </Card>
      ) : (
        <>
          <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
            <Tile label="Deploys per month" value={s && fmt.perMonth(s.deploys_per_month)} note={s && `${s.deploys} releases ${period}`} />
            <Tile
              label="Change failure rate"
              value={s && orDash(s.change_failure_rate, fmt.pct)}
              note={s && (s.deploys ? `${s.failures} of ${s.deploys} releases marked as failures` : 'No releases')}
            />
            <Tile
              label="Lead time for changes (median)"
              value={s && orDash(s.median_lead_time_days, fmt.days)}
              note={
                s &&
                (s.lead_time_samples
                  ? `Average ${fmt.days(s.avg_lead_time_days ?? 0)} over ${s.lead_time_samples} releases`
                  : 'Not computed yet')
              }
            />
            <Tile label="Tickets per month" value={s && fmt.perMonth(s.tickets_per_month)} note={s && `${s.tickets} tickets ${period}`} />
          </div>

          <div className="grid gap-4 lg:grid-cols-3">
            <ChartCard title="Deploys" description="Releases per month; this month so far. Click a month to list its releases.">
              {chart('deploys', { kind: 'bar', format: fmt.count, unit: 'deploys', integer: true })}
            </ChartCard>
            <ChartCard title="Lead time for changes" description="Median days from first commit to release.">
              {chart('median_lead_time_days', { kind: 'line', format: fmt.days, axisFormat: fmt.axisDays, unit: 'median lead time' })}
            </ChartCard>
            <ChartCard title="Change failure rate" description="Releases tagged [hotfix], [rollback], [revert] and similar.">
              {chart('change_failure_rate', { kind: 'bar', format: fmt.pct, axisFormat: fmt.axisPct, unit: 'of releases failed' })}
            </ChartCard>
          </div>

          <ProjectTable metrics={m} onPick={(id) => setParam('project', String(id))} />
        </>
      )}

      <ReleaseList
        rows={releases.data?.pages.flat()}
        error={releases.error}
        jiraUrl={m?.jira_url ?? null}
        month={month}
        onClearMonth={() => setParam('month', null)}
        hasMore={releases.hasNextPage}
        loadingMore={releases.isFetchingNextPage}
        onMore={() => releases.fetchNextPage()}
      />

      <BugsSection {...rangeDays(range)} team={team} jiraConfigured={status?.jira} />
    </div>
  )
}

function Tile({ label, value, note }: { label: string; value: string | undefined; note: string | undefined }) {
  return (
    <Card size="sm">
      <CardContent className="flex flex-col gap-1">
        <p className="text-xs text-muted-foreground">{label}</p>
        {value === undefined ? (
          <Skeleton className="h-8 w-20" />
        ) : (
          <p className="text-3xl font-semibold">{value}</p>
        )}
        <p className="min-h-4 text-xs text-muted-foreground">{note}</p>
      </CardContent>
    </Card>
  )
}

function ChartCard({ title, description, children }: { title: string; description: string; children: React.ReactNode }) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>{title}</CardTitle>
        <CardDescription>{description}</CardDescription>
      </CardHeader>
      <CardContent>{children}</CardContent>
    </Card>
  )
}

type ProjectRow = Metrics['by_project'][number]
const PROJECT_SORTS = {
  deploys: { label: 'Deploys', value: (p: ProjectRow) => p.deploys },
  lead: { label: 'Lead time (median)', value: (p: ProjectRow) => p.median_lead_time_days },
  cfr: { label: 'Change failure rate', value: (p: ProjectRow) => p.change_failure_rate },
} as const
type ProjectSort = keyof typeof PROJECT_SORTS

function ProjectTable({ metrics, onPick }: { metrics: Metrics | undefined; onPick: (id: number) => void }) {
  const [sort, setSort] = useState<{ key: ProjectSort; desc: boolean }>({ key: 'deploys', desc: true })
  const value = PROJECT_SORTS[sort.key].value
  // Projects without a value (no releases, no lead times) go last either way.
  const rows = [...(metrics?.by_project ?? [])].sort((a, b) => {
    const va = value(a)
    const vb = value(b)
    if (va == null || vb == null) return va == null ? (vb == null ? 0 : 1) : -1
    return sort.desc ? vb - va : va - vb
  })
  const header = (key: ProjectSort) => (
    <TableHead className="text-right" aria-sort={sort.key === key ? (sort.desc ? 'descending' : 'ascending') : undefined}>
      <button
        className="inline-flex items-center gap-1 hover:text-foreground"
        onClick={() => setSort({ key, desc: sort.key === key ? !sort.desc : true })}
      >
        {PROJECT_SORTS[key].label}
        {sort.key === key && (sort.desc ? <ArrowDown className="size-3" aria-hidden /> : <ArrowUp className="size-3" aria-hidden />)}
      </button>
    </TableHead>
  )
  return (
    <Card>
      <CardHeader>
        <CardTitle>By project</CardTitle>
        <CardDescription>Click a project to filter the page to it.</CardDescription>
      </CardHeader>
      <CardContent>
        {!metrics ? (
          <Skeleton className="h-40" />
        ) : rows.length === 0 ? (
          <p className="text-sm text-muted-foreground">No projects match these filters.</p>
        ) : (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Project</TableHead>
                <TableHead>Teams</TableHead>
                {header('deploys')}
                <TableHead className="text-right">Per month</TableHead>
                {header('lead')}
                {header('cfr')}
                <TableHead className="text-right">Tickets</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.map((p) => (
                <TableRow key={p.project_id}>
                  <TableCell>
                    <button className="font-medium hover:underline" onClick={() => onPick(p.project_id)}>
                      {p.name}
                    </button>
                    <div className="text-xs text-muted-foreground">{p.repo}</div>
                  </TableCell>
                  <TableCell className="text-xs">{p.teams.join(', ') || '—'}</TableCell>
                  <TableCell className="text-right tabular-nums">{p.deploys}</TableCell>
                  <TableCell className="text-right tabular-nums">{fmt.perMonth(p.deploys_per_month)}</TableCell>
                  <TableCell className="text-right tabular-nums">{orDash(p.median_lead_time_days, fmt.days)}</TableCell>
                  <TableCell className="text-right tabular-nums">{orDash(p.change_failure_rate, fmt.pct)}</TableCell>
                  <TableCell className="text-right tabular-nums">{p.tickets}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </CardContent>
    </Card>
  )
}

function ReleaseList({
  rows,
  error,
  jiraUrl,
  month,
  onClearMonth,
  hasMore,
  loadingMore,
  onMore,
}: {
  rows: ReleaseRow[] | undefined
  error: Error | null
  jiraUrl: string | null
  month: string | null
  onClearMonth: () => void
  hasMore: boolean
  loadingMore: boolean
  onMore: () => void
}) {
  const colorOf = useTeamColors()
  return (
    <Card>
      <CardHeader>
        <CardTitle>Releases</CardTitle>
        <CardDescription>Newest first. Shared repos split by the Jira keys in their commits.</CardDescription>
        <CardAction className="flex items-center gap-2">
          {month && (
            <span className="inline-flex items-center gap-1 rounded-full border bg-muted/60 py-0.5 pr-1 pl-2.5 text-xs">
              Showing {longMonth(month)} ·
              <button onClick={onClearMonth} className="inline-flex items-center gap-0.5 rounded-full px-1 hover:bg-muted" aria-label="Clear month">
                clear <X className="size-3" aria-hidden />
              </button>
            </span>
          )}
          <Button
            variant="outline"
            size="sm"
            disabled={!rows?.length}
            onClick={() => rows && downloadCsv(rows)}
            title="The releases loaded below, as CSV"
          >
            <Download /> CSV
          </Button>
        </CardAction>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        {error ? (
          <p className="text-sm text-destructive">Could not load releases: {error.message}</p>
        ) : !rows ? (
          <Skeleton className="h-40" />
        ) : rows.length === 0 ? (
          <p className="text-sm text-muted-foreground">No releases in this range.</p>
        ) : (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Released</TableHead>
                <TableHead>Project</TableHead>
                <TableHead>Release</TableHead>
                <TableHead>Teams</TableHead>
                <TableHead className="text-right">Lead time</TableHead>
                <TableHead>Outcome</TableHead>
                <TableHead>Tickets</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.map((r) => (
                <TableRow key={r.id}>
                  <TableCell className="text-xs" title={formatDateTime(r.released_at)}>
                    {timeAgo(r.released_at)}
                  </TableCell>
                  <TableCell className="font-medium">{r.project_name}</TableCell>
                  <TableCell>
                    {r.url ? (
                      <a href={r.url} target="_blank" rel="noreferrer" className="font-mono text-xs hover:underline">
                        {r.tag}
                      </a>
                    ) : (
                      <span className="font-mono text-xs">{r.tag}</span>
                    )}
                  </TableCell>
                  <TableCell>
                    {r.teams.length ? (
                      <div className="flex flex-wrap gap-x-3 gap-y-1">
                        {r.teams.map((t) => (
                          <span key={t} className="inline-flex items-center gap-1.5 text-xs">
                            <span className="size-2 rounded-full" style={{ background: colorOf(t) }} aria-hidden />
                            {t}
                          </span>
                        ))}
                      </div>
                    ) : (
                      <span className="text-xs text-muted-foreground">—</span>
                    )}
                  </TableCell>
                  <TableCell className="text-right text-xs tabular-nums">{orDash(r.lead_time_days, fmt.days)}</TableCell>
                  <TableCell>
                    {r.prerelease ? (
                      <span className="text-xs text-muted-foreground" title="Prereleases are not counted as deploys">
                        Prerelease
                      </span>
                    ) : r.is_failed ? (
                      <span className="inline-flex items-center gap-1 text-xs" style={{ color: 'var(--viz-critical)' }}>
                        <CircleX className="size-3.5" aria-hidden /> Failure marker
                      </span>
                    ) : (
                      <span className="inline-flex items-center gap-1 text-xs text-muted-foreground">
                        <CircleCheck className="size-3.5" aria-hidden /> OK
                      </span>
                    )}
                  </TableCell>
                  <TableCell className="max-w-64 text-xs">
                    {r.tickets.length ? (
                      <span className="flex flex-wrap gap-x-2 gap-y-0.5 font-mono">
                        {r.tickets.map((key) =>
                          jiraUrl ? (
                            <a key={key} href={`${jiraUrl}/browse/${key}`} target="_blank" rel="noreferrer" className="hover:underline">
                              {key}
                            </a>
                          ) : (
                            <span key={key}>{key}</span>
                          ),
                        )}
                      </span>
                    ) : (
                      <span className="text-muted-foreground">—</span>
                    )}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
        {hasMore && (
          <Button variant="outline" size="sm" className="self-center" onClick={onMore} disabled={loadingMore}>
            {loadingMore ? 'Loading…' : 'Show more'}
          </Button>
        )}
      </CardContent>
    </Card>
  )
}
