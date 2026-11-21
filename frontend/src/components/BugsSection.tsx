import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Download, RefreshCw } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import {
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { toast } from 'sonner'
import { Button, buttonVariants } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Skeleton } from '@/components/ui/skeleton'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { api, type BugDay, type BugSummary } from '@/lib/api'
import { formatDateTime, timeAgo } from '@/lib/time'
import { cn } from '@/lib/utils'

const RANGES = [30, 90, 180] as const
const tick = { fill: 'var(--viz-muted)', fontSize: 11 }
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
    mutationFn: () => api.syncBugs(),
    onSuccess: async (run) => {
      await qc.cancelQueries({ queryKey: ['bug-sync'] })
      qc.setQueryData(['bug-sync'], run)
    },
    onError: (e) => toast.error(e.message),
  })
  return { latest: latest.data, running: latest.data?.status === 'running' || start.isPending, start: () => start.mutate() }
}

/** Created vs resolved Jira bugs per day for the selected team (or all teams). */
export function BugsSection({ team, jiraConfigured }: { team: string | null; jiraConfigured: boolean | undefined }) {
  const [days, setDays] = useState<number>(90)
  const bugs = useQuery({ queryKey: ['bugs', days, team], queryFn: () => api.bugs(days, team) })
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
            {team ? ` (team ${team})` : ''}. Set each team's Jira projects in Settings → Teams & tags. Days are UTC.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <div role="group" aria-label="Bug time range" className="flex rounded-md border p-0.5">
            {RANGES.map((r) => (
              <button
                key={r}
                aria-pressed={days === r}
                onClick={() => setDays(r)}
                className={cn(
                  'rounded-sm px-3 py-1 text-xs',
                  days === r ? 'bg-primary text-primary-foreground' : 'text-muted-foreground hover:text-foreground',
                )}
              >
                {r} days
              </button>
            ))}
          </div>
          {b?.synced_at && (
            <span className="text-xs text-muted-foreground" title={formatDateTime(b.synced_at)}>
              Jira data {timeAgo(b.synced_at)}
            </span>
          )}
          <a href={api.bugsCsvUrl(days, team)} download className={buttonVariants({ variant: 'outline', size: 'sm' })}>
            <Download /> CSV
          </a>
          <Button
            variant="outline"
            size="sm"
            onClick={sync.start}
            disabled={sync.running || jiraConfigured === false}
            title={jiraConfigured === false ? 'Set JIRA_URL, JIRA_USER and JIRA_TOKEN' : undefined}
          >
            <RefreshCw className={cn(sync.running && 'animate-spin')} />
            {sync.running ? 'Refreshing…' : 'Refresh Jira'}
          </Button>
        </div>
      </div>

      {bugs.error && <p className="text-sm text-destructive">Could not load bugs: {bugs.error.message}</p>}
      {b && !b.synced_at && (
        <p className="rounded-lg border bg-muted/40 p-3 text-sm text-muted-foreground">
          No Jira data yet. Use <strong className="text-foreground">Refresh Jira</strong> to fetch the last year of bugs.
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
        <Card className="lg:col-span-2">
          <CardHeader>
            <CardTitle>Created vs resolved per day</CardTitle>
            <CardDescription>
              Resolved counts fixes only. Bugs closed as {b ? notFixedList(b.not_fixed_resolutions) : '…'} leave the
              backlog but are not counted as resolved.
            </CardDescription>
          </CardHeader>
          <CardContent>{b ? <DailyChart data={b.daily} /> : <Skeleton className="h-[240px]" />}</CardContent>
        </Card>
        <Card>
          <CardHeader>
            <CardTitle>Open bugs</CardTitle>
            <CardDescription>Backlog at the end of each day.</CardDescription>
          </CardHeader>
          <CardContent>{b ? <DailyChart data={b.daily} backlog /> : <Skeleton className="h-[240px]" />}</CardContent>
        </Card>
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

function DailyChart({ data, backlog = false }: { data: BugDay[]; backlog?: boolean }) {
  const summary = backlog
    ? `Open bugs, ${data[0]?.open ?? 0} on ${data[0] ? dayLabel(data[0].date, true) : ''} to ${data.at(-1)?.open ?? 0} on ${data.at(-1) ? dayLabel(data.at(-1)!.date, true) : ''}`
    : `Bugs created and resolved per day: ${data.reduce((n, d) => n + d.created, 0)} created, ${data.reduce((n, d) => n + d.resolved, 0)} resolved`
  return (
    <div role="img" aria-label={summary}>
      <ResponsiveContainer width="100%" height={240}>
        <LineChart data={data} margin={{ top: 8, right: 8, bottom: 0, left: 0 }} accessibilityLayer>
          <CartesianGrid vertical={false} stroke="var(--viz-grid)" />
          <XAxis
            dataKey="date"
            tick={tick}
            tickLine={false}
            axisLine={{ stroke: 'var(--viz-axis)' }}
            tickFormatter={(d: string) => dayLabel(d)}
            minTickGap={24}
          />
          <YAxis tick={tick} tickLine={false} axisLine={false} width={32} allowDecimals={false} />
          <Tooltip
            labelFormatter={(d) => dayLabel(String(d), true)}
            contentStyle={{ background: 'var(--popover)', border: '1px solid var(--border)', borderRadius: 6, fontSize: 12 }}
          />
          {backlog ? (
            <Line dataKey="open" name="open" stroke="var(--viz-series-1)" strokeWidth={2} dot={false} isAnimationActive={false} />
          ) : (
            <>
              <Legend iconType="plainline" wrapperStyle={{ fontSize: 12 }} />
              <Line
                dataKey="created"
                name="created"
                stroke="var(--viz-critical)"
                strokeWidth={2}
                dot={false}
                isAnimationActive={false}
              />
              <Line
                dataKey="resolved"
                name="resolved"
                stroke="var(--viz-good)"
                strokeWidth={2}
                strokeDasharray="5 3"
                dot={false}
                isAnimationActive={false}
              />
            </>
          )}
        </LineChart>
      </ResponsiveContainer>
    </div>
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
