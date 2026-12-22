import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  ChevronDown,
  ChevronRight,
  CircleCheck,
  CircleDashed,
  CircleX,
  ExternalLink,
  MessageSquare,
  RefreshCw,
  Search,
  TriangleAlert,
} from 'lucide-react'
import { type ReactNode, useCallback, useEffect, useRef, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { Avatar, AvatarStack } from '@/components/Avatar'
import { MergePrDialog } from '@/components/MergePrDialog'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Skeleton } from '@/components/ui/skeleton'
import { Switch } from '@/components/ui/switch'
import { api, parseDate, type QueuePr, type QueueSection } from '@/lib/api'
import { timeAgo } from '@/lib/time'
import { cn } from '@/lib/utils'

const SECTIONS: { id: QueueSection; title: string; description: string; merge?: boolean; collapsed?: boolean }[] = [
  {
    id: 'mine_ready',
    title: 'My PRs · ready to merge',
    description: "Approved under the repo's review rules (where reviews aren't required: approved, with no changes requested).",
    merge: true,
  },
  {
    id: 'mine_action',
    title: 'My PRs · needs my action',
    description: 'Changes requested, unresolved threads, or comments from others.',
  },
  {
    id: 'mine_waiting',
    title: 'My PRs · waiting for review',
    description: 'Nobody has commented yet, or more approvals are required.',
  },
  {
    id: 'needs_review',
    title: 'Needs my review',
    description: "Others' PRs where your review is requested, or with commits since your last comment or review.",
  },
  {
    id: 'reviewed',
    title: 'Reviewed by me',
    description: "Others' PRs you reviewed or commented on, with nothing new since.",
    collapsed: true,
  },
  { id: 'others', title: 'Other open PRs', description: 'Everything else open in your projects.' },
]

const CI_OPTIONS = {
  all: 'Any CI status',
  success: 'CI passing',
  failure: 'CI failing',
  pending: 'CI running',
  none: 'CI unknown',
} as const
const DECISION_OPTIONS = {
  all: 'Any review decision',
  approved: 'Approved',
  changes_requested: 'Changes requested',
  review_required: 'Review required',
  none: 'No decision (reviews not required)',
} as const
const AGE_OPTIONS = { all: 'Any age', '3': 'Older than 3 days', '7': 'Older than a week', '14': 'Older than 2 weeks', '30': 'Older than a month' } as const
// Oldest first by default: a PR that has waited longest is the likeliest to rot or block a release.
const SORT_OPTIONS = { oldest: 'Oldest first', newest: 'Newest first', activity: 'Recent activity', smallest: 'Smallest first' } as const

const ANY = '*'
const FILTER_KEYS = ['q', 'team', 'project', 'author', 'ci', 'decision', 'age', 'drafts', 'bots'] as const
const pick = <T extends object>(options: T, value: string | null, fallback: keyof T) =>
  (value !== null && value in options ? value : fallback) as keyof T

function useNow(intervalMs: number) {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), intervalMs)
    return () => clearInterval(id)
  }, [intervalMs])
  return now
}

const isTyping = (target: EventTarget | null) =>
  target instanceof HTMLElement &&
  (target.isContentEditable || !!target.closest('input, textarea, select, [role="combobox"], [role="listbox"]'))

export default function PrQueuePage() {
  const [params, setParams] = useSearchParams()
  const setParam = (key: string, value: string | null) =>
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev)
        if (value) next.set(key, value)
        else next.delete(key)
        return next
      },
      { replace: true },
    )
  const clearFilters = () =>
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev)
        FILTER_KEYS.forEach((k) => next.delete(k))
        return next
      },
      { replace: true },
    )

  const query = useQuery({ queryKey: ['pr-queue'], queryFn: () => api.prQueue(), staleTime: 5 * 60_000 })
  const { data } = query
  const qc = useQueryClient()
  // The server caches the queue briefly; an explicit refresh asks it to rebuild from GitHub.
  const refresh = useCallback(() => {
    qc.fetchQuery({ queryKey: ['pr-queue'], queryFn: () => api.prQueue(true), staleTime: 0 }).catch(() => {})
  }, [qc])
  const now = useNow(30_000)
  const searchRef = useRef<HTMLInputElement>(null)
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.metaKey || e.ctrlKey || e.altKey || isTyping(e.target)) return
      if (e.key === '/') {
        e.preventDefault()
        searchRef.current?.focus()
      } else if (e.key === 'r') {
        refresh()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [refresh])

  const all = data ? SECTIONS.flatMap((s) => data[s.id]) : []
  const teams = [...new Set(all.flatMap((p) => p.teams))].sort()
  const projects = [...new Set(all.flatMap((p) => p.project_names))].sort()
  const authors = [...new Set(all.map((p) => p.author?.login).filter((a): a is string => !!a))].sort()
  // A selection that vanished after a refetch (or from a stale link) counts as "all" instead of hiding every row.
  const known = (value: string | null, options: string[]) => (value !== null && options.includes(value) ? value : null)
  const team = known(params.get('team'), teams)
  const project = known(params.get('project'), projects)
  const author = known(params.get('author'), authors)
  const text = (params.get('q') ?? '').trim().toLowerCase()
  const ci = pick(CI_OPTIONS, params.get('ci'), 'all')
  const decision = pick(DECISION_OPTIONS, params.get('decision'), 'all')
  const age = pick(AGE_OPTIONS, params.get('age'), 'all')
  const sort = pick(SORT_OPTIONS, params.get('sort'), 'oldest')
  const showDrafts = params.get('drafts') === '1'
  const showBots = params.get('bots') === '1'
  const active = [team, project, author, text, ci !== 'all', decision !== 'all', age !== 'all', showDrafts, showBots].filter(Boolean).length

  const keep = (p: QueuePr) =>
    (showDrafts || !p.draft) &&
    (showBots || !p.is_bot) &&
    (team === null || p.teams.includes(team)) &&
    (project === null || p.project_names.includes(project)) &&
    (author === null || p.author?.login === author) &&
    (!text || matches(p, text)) &&
    (ci === 'all' || (ci === 'none' ? p.ci_state === null : ci === 'failure' ? p.ci_state === 'failure' || p.ci_state === 'error' : p.ci_state === ci)) &&
    (decision === 'all' || (p.review_decision ?? 'none') === decision) &&
    (age === 'all' || now - parseDate(p.created_at).getTime() > Number(age) * 86_400_000)
  const order = (rows: QueuePr[]) => [...rows].sort(SORTERS[sort])
  const errorRepos = data ? new Set(data.errors.map((e) => e.repo)).size : 0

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
          {data && <span className="text-xs text-muted-foreground">fetched {timeAgo(data.fetched_at, now)}</span>}
          <Button variant="outline" size="sm" onClick={refresh} disabled={query.isFetching} title="Refresh (r)">
            <RefreshCw className={cn(query.isFetching && 'animate-spin')} />
            Refresh
          </Button>
        </div>
      </div>

      <div className="flex flex-col gap-3">
        <div className="flex flex-wrap items-center gap-3">
          <div className="relative">
            <Search className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" aria-hidden />
            <Input
              ref={searchRef}
              type="search"
              placeholder="Title, #number, repo or branch  ( / )"
              aria-label="Search PRs"
              value={params.get('q') ?? ''}
              onChange={(e) => setParam('q', e.target.value)}
              onKeyDown={(e) => e.key === 'Escape' && e.currentTarget.blur()}
              className="w-72 pl-8"
            />
          </div>
          <FilterSelect
            label="Project"
            value={project ?? ANY}
            options={{ [ANY]: 'All projects', ...Object.fromEntries(projects.map((n) => [n, n])) }}
            onChange={(v) => setParam('project', v === ANY ? null : v)}
            className="w-44"
          />
          <FilterSelect
            label="Author"
            value={author ?? ANY}
            options={{ [ANY]: 'Any author', ...Object.fromEntries(authors.map((a) => [a, a])) }}
            onChange={(v) => setParam('author', v === ANY ? null : v)}
            className="w-40"
          />
          <FilterSelect label="CI status" value={ci} options={CI_OPTIONS} onChange={(v) => setParam('ci', v === 'all' ? null : v)} className="w-36" />
          <FilterSelect
            label="Review decision"
            value={decision}
            options={DECISION_OPTIONS}
            onChange={(v) => setParam('decision', v === 'all' ? null : v)}
            className="w-52"
          />
          <FilterSelect label="Age" value={age} options={AGE_OPTIONS} onChange={(v) => setParam('age', v === 'all' ? null : v)} className="w-40" />
        </div>
        <div className="flex flex-wrap items-center gap-x-4 gap-y-3">
          <div className="flex flex-wrap gap-1" role="group" aria-label="Team">
            {[null, ...teams].map((t) => (
              <button
                key={t ?? 'all'}
                aria-pressed={team === t}
                onClick={() => setParam('team', t)}
                className={cn('rounded-full border px-3 py-0.5 text-xs', team === t ? 'bg-primary text-primary-foreground' : 'hover:bg-muted')}
              >
                {t ?? 'all teams'}
              </button>
            ))}
          </div>
          <label className="flex items-center gap-2 text-xs text-muted-foreground">
            <Switch size="sm" checked={showDrafts} onCheckedChange={(on) => setParam('drafts', on ? '1' : null)} />
            Show drafts
          </label>
          <label className="flex items-center gap-2 text-xs text-muted-foreground">
            <Switch size="sm" checked={showBots} onCheckedChange={(on) => setParam('bots', on ? '1' : null)} />
            Show bots
          </label>
          <FilterSelect
            label="Sort"
            value={sort}
            options={SORT_OPTIONS}
            onChange={(v) => setParam('sort', v === 'oldest' ? null : v)}
            className="w-40"
          />
          {active > 0 && (
            <span className="text-xs text-muted-foreground">
              {active} {active === 1 ? 'filter' : 'filters'} active ·{' '}
              <button onClick={clearFilters} className="font-medium text-foreground underline-offset-2 hover:underline">
                Clear filters
              </button>
            </span>
          )}
        </div>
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

      {query.isLoading
        ? SECTIONS.map((s) => (
            <section key={s.id} className="flex flex-col gap-3" aria-busy>
              <span className="text-base font-semibold text-muted-foreground">{s.title}</span>
              <Skeleton className="h-28 w-full rounded-xl" />
            </section>
          ))
        : data &&
          SECTIONS.map((s) => (
            <Section key={s.id} section={s} rows={order(data[s.id].filter(keep))} total={data[s.id].length} />
          ))}
    </div>
  )
}

function matches(p: QueuePr, text: string) {
  const number = text.replace(/^#/, '')
  if (/^\d+$/.test(number) && String(p.number).startsWith(number)) return true
  return [p.title, p.repo, p.head, p.base, ...p.project_names].some((v) => v.toLowerCase().includes(text))
}

const time = (value: string) => parseDate(value).getTime()
const size = (p: QueuePr) => (p.additions === null || p.deletions === null ? Infinity : p.additions + p.deletions)
const SORTERS: Record<keyof typeof SORT_OPTIONS, (a: QueuePr, b: QueuePr) => number> = {
  oldest: (a, b) => time(a.created_at) - time(b.created_at),
  newest: (a, b) => time(b.created_at) - time(a.created_at),
  activity: (a, b) => time(b.last_activity?.at ?? b.created_at) - time(a.last_activity?.at ?? a.created_at),
  smallest: (a, b) => size(a) - size(b) || time(a.created_at) - time(b.created_at),
}

function FilterSelect<T extends Record<string, string>>({
  label,
  value,
  options,
  onChange,
  className,
}: {
  label: string
  value: string
  options: T
  onChange: (value: string | null) => void
  className?: string
}) {
  return (
    <Select value={value} onValueChange={(v) => onChange((v as string | null) || null)}>
      <SelectTrigger className={className} aria-label={label}>
        <SelectValue>{options[value]}</SelectValue>
      </SelectTrigger>
      <SelectContent>
        {Object.entries(options).map(([v, l]) => (
          <SelectItem key={v} value={v}>
            {l}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  )
}

const OPEN_KEY = 'tiamat.prQueue.open'

/** Open/closed per section the user toggled; others use the section's default. */
function loadOpen(): Record<string, boolean> {
  try {
    const saved = JSON.parse(localStorage.getItem(OPEN_KEY) ?? '{}')
    return saved && typeof saved === 'object' && !Array.isArray(saved) ? saved : {}
  } catch {
    return {}
  }
}

function Section({ section, rows, total }: { section: (typeof SECTIONS)[number]; rows: QueuePr[]; total: number }) {
  const [open, setOpen] = useState(() => loadOpen()[section.id] ?? !section.collapsed)
  // An empty section starts collapsed; opening it then only lasts until it has PRs again.
  const [peekEmpty, setPeekEmpty] = useState(false)
  const empty = rows.length === 0
  const shown = empty ? peekEmpty : open
  const toggle = () => {
    if (empty) return setPeekEmpty(!peekEmpty)
    localStorage.setItem(OPEN_KEY, JSON.stringify({ ...loadOpen(), [section.id]: !open }))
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
            {section.title}{' '}
            <span className="text-sm font-normal text-muted-foreground">
              ({rows.length === total ? total : `${rows.length} of ${total}`})
            </span>
          </span>
          <span className="block text-sm text-muted-foreground">{section.description}</span>
        </span>
      </button>
      {shown &&
        (empty ? (
          <p className="rounded-xl border border-dashed p-4 text-sm text-muted-foreground">
            {total > 0 ? `All ${total} hidden by filters.` : 'Nothing here.'}
          </p>
        ) : (
          rows.map((pr) => <PrCard key={`${pr.project_id}-${pr.number}`} pr={pr} merge={!!section.merge} />)
        ))}
    </section>
  )
}

/** One PR as a conversation: who opened it, who reviews it, and the newest comment or review. */
function PrCard({ pr, merge }: { pr: QueuePr; merge: boolean }) {
  const author = pr.author?.login ?? 'unknown'
  // Approvals and threads come from pass-2 details: your PRs and others' you took part in.
  const detailed = pr.mergeable_state !== null
  const requested = [...pr.requested_reviewers, ...pr.requested_teams.map((t) => `@${t}`)]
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
            {pr.draft && (
              <Badge variant="outline" className="mr-1.5">
                draft
              </Badge>
            )}
            {pr.release_flow && (
              <Badge variant="outline" className="mr-1.5 border-violet-300 text-violet-700 dark:border-violet-800 dark:text-violet-300">
                release flow
              </Badge>
            )}
            {author}
            {pr.is_bot && ' (bot)'} wants to merge <code className="font-mono">{pr.head}</code> into{' '}
            <code className="font-mono">{pr.base}</code> · opened {timeAgo(pr.created_at)}
          </p>
          <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs">
            <CiStatus state={pr.ci_state} />
            {pr.additions !== null && pr.deletions !== null && (
              <span className="font-mono" title={`${pr.additions} added, ${pr.deletions} removed`}>
                <span className="text-emerald-600 dark:text-emerald-400">+{pr.additions}</span>{' '}
                <span className="text-destructive">−{pr.deletions}</span>
              </span>
            )}
            {pr.labels.map((l) => (
              <Badge key={l} variant="secondary" className="font-normal">
                {l}
              </Badge>
            ))}
          </div>
        </div>
        <div className="shrink-0 rounded-full bg-muted/60 px-2.5 py-0.5 text-xs">
          <ReviewStatus pr={pr} detailed={detailed} />
        </div>
      </div>

      <div className="mt-3 flex flex-wrap gap-x-8 gap-y-3 border-t border-dashed pt-3 text-xs">
        <People label="Review requested" logins={requested} className="text-foreground" />
        {detailed && (
          <>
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
          </>
        )}
      </div>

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

function Group({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-1">
      <span className="text-[11px] tracking-wide text-muted-foreground uppercase">{label}</span>
      <span className="flex min-h-5 flex-wrap items-center gap-1.5">{children}</span>
    </div>
  )
}

function People({ label, logins, className }: { label: string; logins: string[]; className: string }) {
  const users = logins.filter((l) => !l.startsWith('@'))
  return (
    <Group label={label}>
      {logins.length ? (
        <>
          {users.length > 0 && <AvatarStack logins={users} />}
          <span className={cn('font-medium', className)}>{logins.join(', ')}</span>
        </>
      ) : (
        <span className="text-muted-foreground">—</span>
      )}
    </Group>
  )
}

function CiStatus({ state }: { state: QueuePr['ci_state'] }) {
  switch (state) {
    case 'success':
      return (
        <span className="inline-flex items-center gap-1 text-emerald-600 dark:text-emerald-400">
          <CircleCheck className="size-3.5" aria-hidden /> CI passing
        </span>
      )
    case 'failure':
    case 'error':
      return (
        <span className="inline-flex items-center gap-1 text-destructive">
          <CircleX className="size-3.5" aria-hidden /> CI failing
        </span>
      )
    case 'pending':
      return (
        <span className="inline-flex items-center gap-1 text-amber-600 dark:text-amber-400">
          <CircleDashed className="size-3.5" aria-hidden /> CI running
        </span>
      )
    default:
      // Also what a token without Checks/Commit statuses read access gets back.
      return (
        <span className="text-muted-foreground" title="No checks reported, or the token can't read them">
          CI unknown
        </span>
      )
  }
}

/** GitHub's review decision; a repo that doesn't require reviews has none, so then the reviews themselves. */
function ReviewStatus({ pr, detailed }: { pr: QueuePr; detailed: boolean }) {
  const decision =
    pr.review_decision ??
    (detailed && pr.changes_requested_by.length > 0
      ? 'changes_requested'
      : detailed && pr.approved_by.length > 0
        ? 'approved'
        : null)
  switch (decision) {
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
      return (
        <span className="text-muted-foreground" title="This repo doesn't require reviews, so GitHub gives no decision">
          No decision
        </span>
      )
  }
}
