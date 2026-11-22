import { useQuery } from '@tanstack/react-query'
import { Info, RefreshCw } from 'lucide-react'
import { useState } from 'react'
import { BugsSection } from '@/components/BugsSection'
import { TeamChart, type TeamPoint } from '@/components/charts/TeamChart'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Skeleton } from '@/components/ui/skeleton'
import { useReleaseSync } from '@/hooks/useReleaseSync'
import { api, type Metrics, type MonthlyMetric, parseDate } from '@/lib/api'
import { formatDateTime, timeAgo } from '@/lib/time'
import { cn } from '@/lib/utils'

/**
 * One range drives the whole page. Every range is whole calendar months (UTC): `offset`
 * skips back from the current month, so "Last month" is the previous full month.
 */
const RANGES = [
  { label: 'This month', months: 1, offset: 0 },
  { label: 'Last month', months: 1, offset: 1 },
  { label: '3 months', months: 3, offset: 0 },
  { label: '6 months', months: 6, offset: 0 },
] as const
type Range = (typeof RANGES)[number]
const DEFAULT_RANGE = RANGES[1]

/** The range as UTC days, `YYYY-MM-DD`, first and last day inclusive (the server caps at today). */
function rangeDays({ months, offset }: Range) {
  const now = new Date()
  const y = now.getUTCFullYear()
  const m = now.getUTCMonth() - offset
  const day = (d: Date) => d.toISOString().slice(0, 10)
  return { start: day(new Date(Date.UTC(y, m - months + 1, 1))), end: day(new Date(Date.UTC(y, m + 1, 0))) }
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
const shortDay = (d: Date) => d.toLocaleDateString(undefined, { month: 'short', day: 'numeric', timeZone: 'UTC' })

/** "Oct 1 – Oct 31" for a past window, "since Nov 1" for one that runs to now. */
function windowLabel(m: Metrics) {
  const start = parseDate(m.window_start)
  const end = parseDate(m.window_end)
  if (end > new Date()) return `since ${shortDay(start)}`
  return `${shortDay(start)} – ${shortDay(new Date(end.getTime() - 86_400_000))}`
}

/** Each month as one x position, with every team's value for `key`. */
function teamPoints(m: Metrics, key: keyof MonthlyMetric): TeamPoint[] {
  return m.monthly.map((row, i) => ({
    key: row.month,
    label: monthDate(row.month).toLocaleDateString(undefined, { month: 'short', timeZone: 'UTC' }),
    longLabel: monthDate(row.month).toLocaleDateString(undefined, { month: 'long', year: 'numeric', timeZone: 'UTC' }),
    partial: row.partial,
    values: Object.fromEntries(
      Object.entries(m.monthly_by_team).map(([team, rows]) => [team, rows[i]?.[key] as number | null]),
    ),
  }))
}

export default function MetricsPage() {
  const [range, setRange] = useState<Range>(DEFAULT_RANGE)
  const { months, offset } = range
  const { data: status } = useQuery({ queryKey: ['status'], queryFn: api.status })
  const metrics = useQuery({
    queryKey: ['metrics', months, offset],
    queryFn: () => api.metrics(months, offset),
  })
  const sync = useReleaseSync()

  const m = metrics.data
  const s = m?.summary
  const teams = m ? Object.keys(m.monthly_by_team) : []
  const noLeadTimes = !!s && s.deploys > 0 && s.lead_time_samples === 0
  const syncedMonths = sync.latest?.details.months
  const period = m ? windowLabel(m) : ''
  const chart = (key: keyof MonthlyMetric, props: Omit<Parameters<typeof TeamChart>[0], 'points' | 'teams'>) =>
    m ? <TeamChart points={teamPoints(m, key)} teams={teams} {...props} /> : <Skeleton className="h-[248px]" />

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
          {sync.latest?.finished_at && (
            <span className="text-xs text-muted-foreground" title={formatDateTime(sync.latest.finished_at)}>
              Data updated {timeAgo(sync.latest.finished_at)}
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

      {/* The one filter: it sets the window for releases and bugs alike. */}
      <div className="flex flex-wrap items-center gap-3">
        <div role="group" aria-label="Time range" className="flex rounded-md border p-0.5">
          {RANGES.map((r) => (
            <button
              key={r.label}
              aria-pressed={range === r}
              onClick={() => setRange(r)}
              className={cn(
                'rounded-sm px-3 py-1 text-xs',
                range === r ? 'bg-primary text-primary-foreground' : 'text-muted-foreground hover:text-foreground',
              )}
            >
              {r.label}
            </button>
          ))}
        </div>
        {m && (
          <span className="text-xs text-muted-foreground">
            {period} · {m.projects} projects
          </span>
        )}
      </div>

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

      {metrics.error && (
        <p className="text-sm text-destructive">Could not load metrics: {metrics.error.message}</p>
      )}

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
        <ChartCard
          title="Deploys"
          description="Releases published per month. A project in several teams counts for each. The current month is lighter and marked “so far”."
        >
          {chart('deploys', { kind: 'bar', format: fmt.count, unit: 'deploys', integer: true })}
        </ChartCard>
        <ChartCard title="Lead time for changes" description="Median days from the oldest commit to its release.">
          {chart('median_lead_time_days', { kind: 'line', format: fmt.days, axisFormat: fmt.axisDays, unit: 'median lead time' })}
        </ChartCard>
        <ChartCard title="Change failure rate" description="Share of releases with [hotfix], [rollback], [revert] and similar markers.">
          {chart('change_failure_rate', { kind: 'bar', format: fmt.pct, axisFormat: fmt.axisPct, unit: 'of releases failed' })}
        </ChartCard>
      </div>

      <BugsSection {...rangeDays(range)} jiraConfigured={status?.jira} />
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
