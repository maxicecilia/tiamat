import { useQuery } from '@tanstack/react-query'
import { ChevronDown, CircleCheck, CircleDashed, CircleX, ExternalLink, RefreshCw, TriangleAlert } from 'lucide-react'
import { useEffect, useState } from 'react'
import { MergePrDialog } from '@/components/MergePrDialog'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Skeleton } from '@/components/ui/skeleton'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { api, type QueuePr } from '@/lib/api'
import { timeAgo } from '@/lib/time'
import { cn } from '@/lib/utils'

const ALL_PROJECTS = 'All projects'

const REVIEW_OPTIONS = {
  all: 'Any review status',
  none: 'No review',
  review_required: 'Review required',
  approved: 'Approved',
  changes_requested: 'Changes requested',
} as const
type ReviewFilter = keyof typeof REVIEW_OPTIONS

const ACTIVITY_OPTIONS = { all: 'Any activity', none: 'No activity', some: 'Has activity' } as const
type ActivityFilter = keyof typeof ACTIVITY_OPTIONS

type Filters = { team: string | null; project: string; review: ReviewFilter; activity: ActivityFilter }
const FILTERS_KEY = 'tiamat.prQueue.filters'
const DEFAULT_FILTERS: Filters = { team: null, project: ALL_PROJECTS, review: 'all', activity: 'all' }

/** Filters survive navigating away and back (and reloads); unknown saved values fall back to defaults. */
function loadFilters(): Filters {
  try {
    const saved = JSON.parse(localStorage.getItem(FILTERS_KEY) ?? '{}')
    return {
      team: typeof saved.team === 'string' ? saved.team : null,
      project: typeof saved.project === 'string' ? saved.project : ALL_PROJECTS,
      review: saved.review in REVIEW_OPTIONS ? saved.review : 'all',
      activity: saved.activity in ACTIVITY_OPTIONS ? saved.activity : 'all',
    }
  } catch {
    return DEFAULT_FILTERS
  }
}

export default function PrQueuePage() {
  const [initial] = useState(loadFilters)
  const [selectedTeam, setTeam] = useState<string | null>(initial.team)
  const [selectedProject, setProject] = useState(initial.project)
  const [review, setReview] = useState<ReviewFilter>(initial.review)
  const [activity, setActivity] = useState<ActivityFilter>(initial.activity)
  useEffect(() => {
    const filters: Filters = { team: selectedTeam, project: selectedProject, review, activity }
    localStorage.setItem(FILTERS_KEY, JSON.stringify(filters))
  }, [selectedTeam, selectedProject, review, activity])
  const query = useQuery({ queryKey: ['pr-queue'], queryFn: api.prQueue, staleTime: 5 * 60_000 })
  const { data } = query

  const all = data ? [...data.pending, ...data.mine_commented, ...data.mine_approved] : []
  const teams = [...new Set(all.flatMap((p) => p.teams))].sort()
  const projects = [...new Set(all.map((p) => p.project_name))].sort()
  // A selection that vanished after a refetch falls back to "all" instead of hiding every row.
  const team = selectedTeam !== null && teams.includes(selectedTeam) ? selectedTeam : null
  const project = projects.includes(selectedProject) ? selectedProject : ALL_PROJECTS
  const keep = (p: QueuePr) =>
    (team === null || p.teams.includes(team)) && (project === ALL_PROJECTS || p.project_name === project)
  // Only for Pending: your own approved PRs are the ones you merge, and yours with comments have activity.
  const keepPending = (p: QueuePr) =>
    keep(p) &&
    (review === 'all' || (p.review_decision ?? 'none') === review) &&
    (activity === 'all' || (activity === 'none') === !p.last_activity)

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold">PR Queue</h1>
          <p className="text-sm text-muted-foreground">
            {data ? `Showing PRs for ${data.me}` : 'Open PRs across your projects'}
          </p>
        </div>
        <div className="flex items-center gap-3">
          {data && <span className="text-xs text-muted-foreground">fetched {timeAgo(data.fetched_at)}</span>}
          <Button variant="outline" size="sm" onClick={() => query.refetch()} disabled={query.isFetching}>
            <RefreshCw className={cn(query.isFetching && 'animate-spin')} />
            Refresh
          </Button>
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-3">
        <div className="flex flex-wrap gap-1" role="group" aria-label="Team">
          {[null, ...teams].map((t) => (
            <button
              key={t ?? 'all'}
              aria-pressed={team === t}
              onClick={() => setTeam(t)}
              className={cn(
                'rounded-full border px-3 py-0.5 text-xs',
                team === t ? 'bg-primary text-primary-foreground' : 'hover:bg-muted',
              )}
            >
              {t ?? 'all teams'}
            </button>
          ))}
        </div>
        <Select value={project} onValueChange={(v) => setProject(v ?? ALL_PROJECTS)}>
          <SelectTrigger className="w-48" aria-label="Project">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={ALL_PROJECTS}>{ALL_PROJECTS}</SelectItem>
            {projects.map((n) => (
              <SelectItem key={n} value={n}>
                {n}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Select value={review} onValueChange={(v) => setReview((v as ReviewFilter) ?? 'all')}>
          <SelectTrigger className="w-44" aria-label="Review status" title="Filters Pending PRs">
            <SelectValue>{REVIEW_OPTIONS[review]}</SelectValue>
          </SelectTrigger>
          <SelectContent>
            {Object.entries(REVIEW_OPTIONS).map(([value, label]) => (
              <SelectItem key={value} value={value}>
                {label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Select value={activity} onValueChange={(v) => setActivity((v as ActivityFilter) ?? 'all')}>
          <SelectTrigger className="w-36" aria-label="Last activity" title="Filters Pending PRs">
            <SelectValue>{ACTIVITY_OPTIONS[activity]}</SelectValue>
          </SelectTrigger>
          <SelectContent>
            {Object.entries(ACTIVITY_OPTIONS).map(([value, label]) => (
              <SelectItem key={value} value={value}>
                {label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>

      {query.isError && (
        <div className="rounded-lg border border-destructive/50 p-3 text-sm text-destructive">{query.error.message}</div>
      )}

      {data && (data.errors.length > 0 || data.truncated.length > 0) && (
        <details className="group rounded-md border bg-muted/40 px-3 py-1.5 text-xs text-muted-foreground">
          <summary className="flex cursor-pointer list-none items-center gap-2 select-none">
            <TriangleAlert className="size-3.5 shrink-0" aria-hidden />
            <span>
              {[
                data.errors.length > 0 &&
                  `${data.errors.length} ${data.errors.length === 1 ? "repo couldn't" : "repos couldn't"} be loaded`,
                data.truncated.length > 0 &&
                  `${data.truncated.length} ${data.truncated.length === 1 ? 'repo has' : 'repos have'} more open PRs than shown`,
              ]
                .filter(Boolean)
                .join(' · ')}
            </span>
            <ChevronDown className="ml-auto size-3.5 transition-transform group-open:rotate-180" aria-hidden />
          </summary>
          <div className="mt-1.5 flex flex-col gap-0.5 pl-5">
            {data.errors.map((e) => (
              <span key={`${e.project_id}-${e.error}`}>
                {e.repo}: {e.error}
              </span>
            ))}
            {data.truncated.map((t) => (
              <span key={`truncated-${t.repo}`}>{t.repo}: only the newest open PRs were fetched</span>
            ))}
          </div>
        </details>
      )}

      {query.isLoading ? (
        <Skeleton className="h-48 w-full" />
      ) : data ? (
        <>
          <Section title="Pending PRs" description="Open PRs from other people, waiting for review." rows={data.pending.filter(keepPending)} decision />
          <Section
            title="Mine with pending comments"
            description="Your PRs that are not approved and have changes requested or unresolved feedback."
            rows={data.mine_commented.filter(keep)}
          />
          <Section
            title="Mine approved"
            description="Your approved PRs, ready to merge."
            rows={data.mine_approved.filter(keep)}
            merge
          />
        </>
      ) : null}
    </div>
  )
}

function Section({ title, description, rows, merge = false, decision = false }: { title: string; description: string; rows: QueuePr[]; merge?: boolean; decision?: boolean }) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>
          {title} <span className="text-sm font-normal text-muted-foreground">({rows.length})</span>
        </CardTitle>
        <CardDescription>{description}</CardDescription>
      </CardHeader>
      <CardContent>
        {rows.length === 0 ? (
          <p className="text-sm text-muted-foreground">Nothing here.</p>
        ) : (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Project</TableHead>
                <TableHead>PR</TableHead>
                <TableHead>Author</TableHead>
                <TableHead>Branches</TableHead>
                <TableHead>Last activity</TableHead>
                <TableHead>Review</TableHead>
                {merge && <TableHead />}
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.map((pr) => (
                <TableRow key={`${pr.project_id}-${pr.number}`}>
                  <TableCell>{pr.project_name}</TableCell>
                  <TableCell className="w-full min-w-48 max-w-0">
                    <a
                      href={pr.url}
                      target="_blank"
                      rel="noreferrer"
                      title={`#${pr.number} ${pr.title}`}
                      className="flex items-center gap-1 hover:underline"
                    >
                      <span className="min-w-0 truncate">
                        #{pr.number} {pr.title}
                      </span>
                      <ExternalLink className="size-3 shrink-0" aria-hidden />
                    </a>
                  </TableCell>
                  <TableCell>
                    <div className="max-w-36 leading-tight">
                      <div className="truncate" title={pr.author?.login ?? undefined}>
                        {pr.author?.login ?? 'unknown'}
                      </div>
                      <div className="text-xs text-muted-foreground">opened {timeAgo(pr.created_at)}</div>
                    </div>
                  </TableCell>
                  <TableCell className="text-xs text-muted-foreground">
                    <div className="max-w-40 truncate" title={`${pr.base} ← ${pr.head}`}>
                      {pr.base} ← {pr.head}
                    </div>
                  </TableCell>
                  <TableCell className="text-xs">
                    {pr.last_activity ? (
                      <div
                        className="max-w-28 leading-tight"
                        title={`${pr.last_activity.kind === 'review' ? 'Review' : 'Comment'} by ${pr.last_activity.login}`}
                      >
                        <div className="truncate">{pr.last_activity.login}</div>
                        <div className="text-muted-foreground">{timeAgo(pr.last_activity.at)}</div>
                      </div>
                    ) : (
                      <span className="text-amber-600 dark:text-amber-400">None yet</span>
                    )}
                  </TableCell>
                  <TableCell>
                    {decision ? <DecisionStatus pr={pr} /> : <ReviewStatus pr={pr} showThreads={merge} />}
                  </TableCell>
                  {merge && (
                    <TableCell className="text-right">
                      <MergePrDialog pr={pr} />
                    </TableCell>
                  )}
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </CardContent>
    </Card>
  )
}

function ReviewStatus({ pr, showThreads }: { pr: QueuePr; showThreads: boolean }) {
  const threads =
    showThreads && pr.unresolved_threads > 0 ? (
      <Badge variant="outline">
        {pr.unresolved_threads} open thread{pr.unresolved_threads === 1 ? '' : 's'}
      </Badge>
    ) : null
  if (pr.details_error) return <Badge variant="outline">Details unavailable</Badge>
  if (pr.changes_requested_by.length > 0) {
    return (
      <span className="inline-flex items-center gap-1 text-destructive" title={`Changes requested by ${pr.changes_requested_by.join(', ')}`}>
        <CircleX className="size-3.5" aria-hidden /> Changes requested
      </span>
    )
  }
  if (pr.approved_by.length > 0) {
    return (
      <span className="inline-flex items-center gap-2">
        <span className="inline-flex items-center gap-1 text-emerald-600 dark:text-emerald-400" title={`Approved by ${pr.approved_by.join(', ')}`}>
          <CircleCheck className="size-3.5" aria-hidden /> Approved
        </span>
        {threads}
      </span>
    )
  }
  return (
    <span className="inline-flex items-center gap-2">
      <span className="inline-flex items-center gap-1 text-muted-foreground">
        <CircleDashed className="size-3.5" aria-hidden />
        {pr.unresolved_threads > 0 ? `${pr.unresolved_threads} unresolved` : 'Awaiting review'}
      </span>
    </span>
  )
}

function DecisionStatus({ pr }: { pr: QueuePr }) {
  switch (pr.review_decision) {
    case 'approved':
      return (
        <span className="inline-flex items-center gap-1 text-emerald-600 dark:text-emerald-400">
          <CircleCheck className="size-3.5" aria-hidden /> Approved
        </span>
      )
    case 'changes_requested':
      return (
        <span className="inline-flex items-center gap-1 text-destructive">
          <CircleX className="size-3.5" aria-hidden /> Changes requested
        </span>
      )
    case 'review_required':
      return (
        <span className="inline-flex items-center gap-1 text-muted-foreground">
          <CircleDashed className="size-3.5" aria-hidden /> Review required
        </span>
      )
    default:
      return <span className="text-muted-foreground">No review</span>
  }
}
