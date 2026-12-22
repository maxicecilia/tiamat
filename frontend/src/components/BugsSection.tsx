import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Download, RefreshCw } from 'lucide-react'
import { useEffect, useRef } from 'react'
import { toast } from 'sonner'
import { Button, buttonVariants } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Skeleton } from '@/components/ui/skeleton'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { TeamChart, type TeamPoint } from '@/components/charts/TeamChart'
import { SyncFailedNote } from '@/components/SyncFailedNote'
import { api, type BugMetrics, type BugSummary } from '@/lib/api'
import { formatDateTime, timeAgo } from '@/lib/time'
import { cn } from '@/lib/utils'

const dayLabel = (d: string, long = false) =>
  new Date(`${d}T00:00:00Z`).toLocaleDateString(undefined, {
    month: 'short',
    day: 'numeric',
    year: long ? 'numeric' : undefined,
    timeZone: 'UTC',
  })

/** Start a Jira sync and follow it until it finishes. */
function useBugSync() {
  const qc = useQueryClient()
  const latest = useQuery({
    queryKey: ['bug-sync'],
    queryFn: api.latestBugSync,
    refetchInterval: (q) => (q.state.data?.status === 'running' ? 2000 : false),
  })
  const runningId = useRef<number | null>(null)
  useEffect(() => {
    const run = latest.data
    if (!run) return
    if (run.status === 'running') runningId.current = run.id
    else if (run.id === runningId.current) {
      runningId.current = null
      qc.invalidateQueries({ queryKey: ['bugs'] })
      const error = (run.details.errors as Record<string, string> | undefined)?.sync
      if (run.status === 'error') toast.error('Jira refresh failed', { description: error })
      else toast.success('Jira bugs refreshed', { description: `${run.details.added ?? 0} new, ${run.details.updated ?? 0} updated` })
    }
  }, [latest.data, qc])
  const start = useMutation({
    mutationFn: (days: number) => api.syncBugs(days),
    onSuccess: async (run) => {
      await qc.cancelQueries({ queryKey: ['bug-sync'] })
      qc.setQueryData(['bug-sync'], run)
    },
    onError: (e) => toast.error(e.message),
  })
  return {
    latest: latest.data,
    running: latest.data?.status === 'running' || start.isPending,
    start: (days: number) => start.mutate(days),
  }
}

/** Days of history a sync needs to cover `start` (at least a year; the API allows 730). */
function syncDays(start: string): number {
  const days = Math.ceil((Date.now() - new Date(`${start}T00:00:00Z`).getTime()) / 86_400_000) + 1
  return Math.min(730, Math.max(365, days))
}

/** Created vs resolved Jira bugs per day for the selected team (or all teams). */
export function BugsSection({
  start,
  end,
  team,
  jiraConfigured,
}: {
  start: string
  end: string
  team: string | null
  jiraConfigured: boolean | undefined
}) {
  const bugs = useQuery({ queryKey: ['bugs', start, end, team], queryFn: () => api.bugs(start, end, team) })
  const sync = useBugSync()
  const b = bugs.data
  const s = b?.summary

  return (
    <section className="flex flex-col gap-4" aria-labelledby="bugs-heading">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h2 id="bugs-heading" className="text-lg font-semibold">Bugs: created vs resolved</h2>
          <p className="text-sm text-muted-foreground">
            Jira {b?.issue_types.join(', ') ?? 'Bug'} issues in {b?.jira_projects.length ? b.jira_projects.join(', ') : 'no projects'}
. Split by team; set each team's Jira projects in Settings → Teams & tags. Days are UTC.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          {b?.synced_at && (
            <span className="text-xs text-muted-foreground" title={formatDateTime(b.synced_at)}>
              Jira data {timeAgo(b.synced_at)}
            </span>
          )}
          <a href={api.bugsCsvUrl(start, end, team)} download className={buttonVariants({ variant: 'outline', size: 'sm' })}>
            <Download /> CSV
          </a>
          <Button
            variant="outline"
            size="sm"
            onClick={() => sync.start(syncDays(start))}
            disabled={sync.running || jiraConfigured === false}
            title={jiraConfigured === false ? 'Set JIRA_URL, JIRA_USER and JIRA_TOKEN' : undefined}
          >
            <RefreshCw className={cn(sync.running && 'animate-spin')} />
            {sync.running ? 'Refreshing…' : 'Refresh Jira'}
          </Button>
        </div>
      </div>

      <SyncFailedNote run={sync.latest} label="Last Jira refresh" />
      {bugs.error && <p className="text-sm text-destructive">Could not load bugs: {bugs.error.message}</p>}
      {b && !b.synced_at && (
        <p className="rounded-lg border bg-muted/40 p-3 text-sm text-muted-foreground">
          No Jira data yet. Use <strong className="text-foreground">Refresh Jira</strong> to fetch bugs for this range.
        </p>
      )}

      <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
        <Stat label="Created" value={s?.created} note={s && `${s.created_per_day.toFixed(2)} per day`} />
        <Stat
          label="Resolved (fixed)"
          value={s?.resolved}
          note={s && `${s.resolved_per_day.toFixed(2)} per day · ${s.discarded} closed without a fix`}
        />
        <Stat
          label="Net change"
          value={s && (s.net > 0 ? `+${s.net}` : String(s.net))}
          note={s && (s.net > 0 ? 'Backlog grew' : s.net < 0 ? 'Backlog shrank' : 'Backlog flat')}
        />
        <Stat
          label="Open now"
          value={s?.open}
          note={s && (s.median_days_to_resolve == null ? 'No resolutions in range' : `Median ${s.median_days_to_resolve}d to resolve`)}
        />
      </div>

      <div className="grid gap-4 lg:grid-cols-3">
        <BugChart
          title="Created per day"
          description="Bugs opened per day."
          data={b}
          field="created"
        />
        <BugChart
          title="Resolved per day"
          description={`Bugs fixed per day. Excludes ${b ? notFixedList(b.not_fixed_resolutions) : '…'}.`}
          data={b}
          field="resolved"
        />
        <BugChart title="Open bugs" description="Open bugs at day’s end." data={b} field="open" />
      </div>

      {b && (
        <Card>
          <CardHeader>
            <CardTitle>{b.teams.length ? 'By team and Jira project' : 'By Jira project'}</CardTitle>
          </CardHeader>
          <CardContent>
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>{b.teams.length ? 'Team / project' : 'Project'}</TableHead>
                  <TableHead className="text-right">Created</TableHead>
                  <TableHead className="text-right">Resolved</TableHead>
                  <TableHead className="text-right" title="Closed without a fix">Not fixed</TableHead>
                  <TableHead className="text-right">Net</TableHead>
                  <TableHead className="text-right">Open now</TableHead>
                  <TableHead className="text-right">Median days to resolve</TableHead>
                  <TableHead>Resolutions</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {b.teams.map((t) => (
                  <BugRow key={`team-${t.team}`} name={t.team} sub={t.jira_projects.join(', ')} row={t} />
                ))}
                {b.by_project.map((p) => (
                  <BugRow key={`project-${p.project}`} name={p.project} sub="Jira project" row={p} />
                ))}
              </TableBody>
            </Table>
          </CardContent>
        </Card>
      )}
    </section>
  )
}

function BugChart({
  title,
  description,
  data,
  field,
}: {
  title: string
  description: string
  data: BugMetrics | undefined
  field: 'created' | 'resolved' | 'open'
}) {
  const byTeam = data ? Object.keys(data.daily_by_team) : []
  // Filtered to one team (or no teams set up), the API sends only the overall daily series.
  const single = data && byTeam.length === 0 ? (data.team ?? 'All') : null
  const teams = single ? [single] : byTeam
  const points: TeamPoint[] = (data?.daily ?? []).map((d, i) => ({
    key: d.date,
    label: dayLabel(d.date),
    longLabel: dayLabel(d.date, true),
    values: single
      ? { [single]: d[field] }
      : Object.fromEntries(teams.map((t) => [t, data!.daily_by_team[t][i]?.[field] ?? null])),
  }))
  return (
    <Card>
      <CardHeader>
        <CardTitle>{title}</CardTitle>
        <CardDescription>{description}</CardDescription>
      </CardHeader>
      <CardContent>
        {data ? (
          <TeamChart points={points} teams={teams} kind="line" format={String} unit={title.toLowerCase()} integer />
        ) : (
          <Skeleton className="h-[248px]" />
        )}
      </CardContent>
    </Card>
  )
}

/** "won't do, duplicate or cannot reproduce" from the lowercase resolution names. */
function notFixedList(names: string[]) {
  if (names.length <= 1) return names[0] ?? 'not fixed'
  return `${names.slice(0, -1).join(', ')} or ${names.at(-1)}`
}

function BugRow({ name, sub, row }: { name: string; sub: string; row: BugSummary }) {
  const resolutions = Object.entries(row.resolutions)
  return (
    <TableRow>
      <TableCell>
        <div className="font-medium">{name}</div>
        <div className="text-xs text-muted-foreground">{sub || '—'}</div>
      </TableCell>
      <TableCell className="text-right tabular-nums">{row.created}</TableCell>
      <TableCell className="text-right tabular-nums">{row.resolved}</TableCell>
      <TableCell className="text-right tabular-nums">{row.discarded}</TableCell>
      <TableCell className="text-right tabular-nums">{row.net > 0 ? `+${row.net}` : row.net}</TableCell>
      <TableCell className="text-right tabular-nums">{row.open}</TableCell>
      <TableCell className="text-right tabular-nums">{row.median_days_to_resolve ?? '—'}</TableCell>
      <TableCell className="text-xs text-muted-foreground">
        {resolutions.length ? resolutions.map(([k, n]) => `${k} ${n}`).join(' · ') : '—'}
      </TableCell>
    </TableRow>
  )
}

function Stat({ label, value, note }: { label: string; value: number | string | undefined; note: string | undefined }) {
  return (
    <Card size="sm">
      <CardContent className="flex flex-col gap-1">
        <p className="text-xs text-muted-foreground">{label}</p>
        {value === undefined ? <Skeleton className="h-8 w-20" /> : <p className="text-3xl font-semibold">{value}</p>}
        <p className="min-h-4 text-xs text-muted-foreground">{note}</p>
      </CardContent>
    </Card>
  )
}
