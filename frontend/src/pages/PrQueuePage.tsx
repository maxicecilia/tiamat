import { useMutation, useQuery } from '@tanstack/react-query'
import { ChevronDown, ChevronRight, CircleCheck, CircleDashed, CircleX, ExternalLink, Loader2, MessageSquare, Sparkles, RefreshCw, TriangleAlert } from 'lucide-react'
import { type ReactNode, useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { toast } from 'sonner'
import { Avatar, AvatarStack } from '@/components/Avatar'
import { MergePrDialog } from '@/components/MergePrDialog'
import { Badge } from '@/components/ui/badge'
import { Button, buttonVariants } from '@/components/ui/button'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Skeleton } from '@/components/ui/skeleton'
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

  const errorRepos = data ? new Set(data.errors.map((e) => e.repo)).size : 0
  const all = data ? [...data.pending, ...data.mine_commented, ...data.mine_waiting, ...data.mine_approved] : []
  const teams = [...new Set(all.flatMap((p) => p.teams))].sort()
  const projects = [...new Set(all.flatMap((p) => p.project_names))].sort()
  // A selection that vanished after a refetch falls back to "all" instead of hiding every row.
  const team = selectedTeam !== null && teams.includes(selectedTeam) ? selectedTeam : null
  const project = projects.includes(selectedProject) ? selectedProject : ALL_PROJECTS
  const keep = (p: QueuePr) =>
    (team === null || p.teams.includes(team)) && (project === ALL_PROJECTS || p.project_names.includes(project))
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
                errorRepos > 0 && `${errorRepos} ${errorRepos === 1 ? 'repo' : 'repos'} had problems loading`,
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
          <Section
            id="mine_approved"
            title="Mine approved"
            description="Your approved PRs, ready to merge."
            rows={data.mine_approved.filter(keep)}
            merge
          />
          <Section
            id="mine_commented"
            title="Mine pending"
            description="Your PRs that are not approved and have changes requested or unresolved feedback, and others' unapproved PRs with commits since your last comment."
            rows={data.mine_commented.filter(keep)}
          />
          <Section
            id="mine_waiting"
            title="Mine waiting"
            description="Your PRs that nobody has reviewed or commented on yet."
            rows={data.mine_waiting.filter(keep)}
          />
          <Section
            id="pending"
            title="Pending"
            description="Open PRs from other people, waiting for review."
            rows={data.pending.filter(keepPending)}
            decision
          />
        </>
      ) : null}
    </div>
  )
}

const COLLAPSED_KEY = 'tiamat.prQueue.collapsed'

function Section({ id, title, description, rows, merge = false, decision = false }: { id: string; title: string; description: string; rows: QueuePr[]; merge?: boolean; decision?: boolean }) {
  const [open, setOpen] = useState(() => !loadCollapsed().includes(id))
  // An empty section starts collapsed; opening it then only lasts until it has PRs again.
  const [peekEmpty, setPeekEmpty] = useState(false)
  const empty = rows.length === 0
  const shown = empty ? peekEmpty : open
  const toggle = () => {
    if (empty) return setPeekEmpty(!peekEmpty)
    const rest = loadCollapsed().filter((k) => k !== id)
    localStorage.setItem(COLLAPSED_KEY, JSON.stringify(open ? [...rest, id] : rest))
    setOpen(!open)
  }
  return (
    <section className="flex flex-col gap-3">
      <button aria-expanded={shown} onClick={toggle} className="group flex items-start gap-1.5 text-left">
        {shown ? (
          <ChevronDown className="mt-1 size-4 shrink-0 text-muted-foreground" aria-hidden />
        ) : (
          <ChevronRight className="mt-1 size-4 shrink-0 text-muted-foreground" aria-hidden />
        )}
        <span>
          <span className="block text-base font-semibold group-hover:underline">
            {title} <span className="text-sm font-normal text-muted-foreground">({rows.length})</span>
          </span>
          <span className="block text-sm text-muted-foreground">{description}</span>
        </span>
      </button>
      {shown &&
        (empty ? (
          <p className="rounded-xl border border-dashed p-4 text-sm text-muted-foreground">Nothing here.</p>
        ) : (
          rows.map((pr) => <PrCard key={`${pr.project_id}-${pr.number}`} pr={pr} merge={merge} decision={decision} />)
        ))}
    </section>
  )
}

/** Section ids the user collapsed; remembered across visits. */
function loadCollapsed(): string[] {
  try {
    const saved = JSON.parse(localStorage.getItem(COLLAPSED_KEY) ?? '[]')
    return Array.isArray(saved) ? saved.filter((k): k is string => typeof k === 'string') : []
  } catch {
    return []
  }
}

/** One PR as a conversation: who opened it, who reviewed it, and the newest comment or review. */
function PrCard({ pr, merge, decision }: { pr: QueuePr; merge: boolean; decision: boolean }) {
  const author = pr.author?.login ?? 'unknown'
  return (
    <div className="rounded-xl border bg-card p-4 text-card-foreground shadow-xs">
      <div className="flex items-start gap-3">
        <Avatar login={author} size={32} />
        <div className="min-w-0 flex-1">
          <a href={pr.url} target="_blank" rel="noreferrer" className="font-semibold hover:underline">
            {pr.title} <span className="font-normal text-muted-foreground">#{pr.number}</span>
          </a>
          <p className="mt-0.5 text-xs text-muted-foreground">
            {/* --primary follows the skin: the green head in Tiamat, the accent in the others. */}
            <span className="mr-1.5 rounded-md bg-primary/15 px-1.5 py-0.5 font-semibold text-primary">{pr.project_name}</span>
            {pr.release_flow && (
              <Badge variant="outline" className="mr-1.5 border-violet-300 text-violet-700 dark:border-violet-800 dark:text-violet-300">
                release flow
              </Badge>
            )}
            {author}
            {pr.author?.bot && ' (bot)'} wants to merge <code className="font-mono">{pr.head}</code> into{' '}
            <code className="font-mono">{pr.base}</code> · opened {timeAgo(pr.created_at)}
          </p>
        </div>
        <div className="shrink-0 rounded-full bg-muted/60 px-2.5 py-0.5 text-xs">
          {decision ? <DecisionStatus pr={pr} /> : <ReviewStatus pr={pr} />}
        </div>
      </div>

      {/* Reviewers and threads are only fetched for your own PRs; others show the decision pill alone. */}
      {!decision && (
        <div className="mt-3 flex flex-wrap gap-x-8 gap-y-3 border-t border-dashed pt-3 text-xs">
          <People label="Approved" logins={pr.approved_by} className="text-emerald-600 dark:text-emerald-400" />
          <People label="Changes requested" logins={pr.changes_requested_by} className="text-destructive" />
          <Group label="Open threads">
            {pr.unresolved_threads > 0 ? (
              <span className="inline-flex items-center gap-1">
                <MessageSquare className="size-3.5" aria-hidden /> {pr.unresolved_threads}
              </span>
            ) : (
              <span className="text-muted-foreground">none</span>
            )}
          </Group>
        </div>
      )}

      <div
        className={cn(
          'mt-3 flex items-center gap-2 rounded-lg px-3 py-2 text-xs',
          pr.last_activity ? 'bg-muted/60' : 'bg-amber-500/10 text-amber-700 dark:text-amber-300',
        )}
      >
        {pr.last_activity ? (
          <>
            <Avatar login={pr.last_activity.login} size={18} />
            <span>
              <span className="font-semibold">{pr.last_activity.login}</span>{' '}
              {pr.last_activity.kind === 'review' ? 'left a review' : 'commented'}
            </span>
            <span className="text-muted-foreground">{timeAgo(pr.last_activity.at)}</span>
          </>
        ) : (
          <>
            <CircleDashed className="size-3.5" aria-hidden />
            <span>Nobody other than the author has commented or reviewed yet</span>
          </>
        )}
        <span className="ml-auto flex items-center gap-2">
          {pr.details_error && <Badge variant="outline">Details unavailable</Badge>}
          <ReviewWithClaude pr={pr} />
          {merge ? (
            <MergePrDialog pr={pr} />
          ) : (
            <a
              href={pr.url}
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-1 text-muted-foreground hover:text-foreground hover:underline"
            >
              View on GitHub <ExternalLink className="size-3" aria-hidden />
            </a>
          )}
        </span>
      </div>
    </div>
  )
}

/** Opens this PR's existing review, or starts a headless Claude Code /pr-review on it. */
function ReviewWithClaude({ pr }: { pr: QueuePr }) {
  const navigate = useNavigate()
  // One shared request for every card (same key as the Reviews page).
  const reviews = useQuery({
    queryKey: ['review-chats'],
    queryFn: api.reviewChats,
    refetchInterval: (q) =>
      q.state.data?.some((c) => c.busy) ? 3000 : q.state.data?.some((c) => c.rereview_hours) ? 60_000 : false,
  })
  const start = useMutation({
    mutationFn: () => api.startReviewChat(pr.url, `${pr.project_name} #${pr.number}: ${pr.title}`),
    onSuccess: (chat) => navigate(`/reviews/${chat.id}`),
    onError: (e) => toast.error(e.message),
  })
  // Newest first; one whose first turn never got a session isn't reopened by the API either.
  const existing = reviews.data?.find((c) => c.pr_url === pr.url && (c.busy || c.session_id))
  if (existing) {
    return (
      <Link to={`/reviews/${existing.id}`} className={buttonVariants({ size: 'xs', variant: 'outline' })}>
        {existing.busy ? <Loader2 className="size-3 animate-spin" aria-hidden /> : <Sparkles className="size-3" aria-hidden />}
        Open review
      </Link>
    )
  }
  return (
    <Button size="xs" variant="outline" onClick={() => start.mutate()} disabled={start.isPending}>
      <Sparkles className="size-3" aria-hidden /> Review with Claude
    </Button>
  )
}

function Group({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-1">
      <span className="text-[11px] tracking-wide text-muted-foreground uppercase">{label}</span>
      <span className="flex min-h-5 flex-wrap items-center gap-1.5">{children}</span>
    </div>
  )
}

function People({ label, logins, className }: { label: string; logins: string[]; className: string }) {
  return (
    <Group label={label}>
      {logins.length ? (
        <>
          <AvatarStack logins={logins} />
          <span className={cn('font-medium', className)}>{logins.join(', ')}</span>
        </>
      ) : (
        <span className="text-muted-foreground">—</span>
      )}
    </Group>
  )
}

/** Details unavailable is shown in the activity bar, so the pill only says where review stands. */
function ReviewStatus({ pr }: { pr: QueuePr }) {
  if (pr.changes_requested_by.length > 0) {
    return (
      <span className="inline-flex items-center gap-1 text-destructive">
        <CircleX className="size-3.5" aria-hidden /> Changes requested
      </span>
    )
  }
  if (pr.approved_by.length > 0) {
    return (
      <span className="inline-flex items-center gap-1 text-emerald-600 dark:text-emerald-400">
        <CircleCheck className="size-3.5" aria-hidden /> Approved
      </span>
    )
  }
  return (
    <span className="inline-flex items-center gap-1 text-muted-foreground">
      <CircleDashed className="size-3.5" aria-hidden /> Awaiting review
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
