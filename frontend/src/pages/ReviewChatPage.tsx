import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowLeft, Clock, ExternalLink, Loader2, Square, TriangleAlert, Wrench } from 'lucide-react'
import { type FormEvent, type KeyboardEvent, useEffect, useRef, useState } from 'react'
import Markdown from 'react-markdown'
import { Link, useParams } from 'react-router-dom'
import remarkGfm from 'remark-gfm'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Skeleton } from '@/components/ui/skeleton'
import { Textarea } from '@/components/ui/textarea'
import { api, type ReviewChat, type ReviewChatItem } from '@/lib/api'
import { formatDateTime } from '@/lib/time'
import { cn } from '@/lib/utils'

export default function ReviewChatPage() {
  const { id = '' } = useParams()
  const qc = useQueryClient()
  const [draft, setDraft] = useState('')
  const bottom = useRef<HTMLDivElement>(null)

  const chat = useQuery({
    queryKey: ['review-chat', id],
    queryFn: () => api.reviewChat(id),
    // Fast while Claude answers; slowly when a scheduled re-review could start on its own.
    refetchInterval: (q) => (q.state.data?.busy ? 1000 : q.state.data?.rereview_hours ? 60_000 : false),
    // Reviews take minutes; keep streaming while the tab or side panel is hidden.
    refetchIntervalInBackground: true,
    refetchOnWindowFocus: true,
    retry: false,
  })
  const send = useMutation({
    mutationFn: (text: string) => api.sendReviewMessage(id, text),
    onSuccess: (data) => {
      qc.setQueryData(['review-chat', id], data)
      setDraft('')
    },
    onError: (e) => toast.error(e.message),
  })
  const stop = useMutation({
    mutationFn: () => api.stopReviewChat(id),
    onError: (e) => toast.error(e.message),
  })

  const itemCount = chat.data?.items.length ?? 0
  const lastLength = chat.data?.items.at(-1)?.text.length ?? 0
  // Follow the stream only while you're at the bottom; scrolling up to read stays put.
  const following = useRef(true)
  useEffect(() => {
    const onScroll = () => {
      following.current = window.innerHeight + window.scrollY >= document.body.scrollHeight - 120
    }
    window.addEventListener('scroll', onScroll, { passive: true })
    return () => window.removeEventListener('scroll', onScroll)
  }, [])
  useEffect(() => {
    if (following.current) bottom.current?.scrollIntoView({ block: 'end' })
  }, [itemCount, lastLength])

  const submit = (e?: FormEvent) => {
    e?.preventDefault()
    const text = draft.trim()
    if (text && !chat.data?.busy && !send.isPending) send.mutate(text)
  }
  const onKey = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault()
      submit()
    }
  }

  if (chat.isError) {
    return (
      <div className="flex flex-col gap-3">
        <BackLink />
        <p className="text-sm text-destructive">{chat.error.message}</p>
      </div>
    )
  }
  if (!chat.data) return <Skeleton className="h-64 w-full" />

  const { title, pr_url, busy, items, session_id, cwd } = chat.data
  return (
    <div className="mx-auto flex max-w-4xl flex-col gap-4">
      <div className="flex flex-col gap-1">
        <BackLink />
        <h1 className="text-xl font-semibold">{title || 'PR review'}</h1>
        <p className="flex flex-wrap items-center gap-x-3 text-xs text-muted-foreground">
          <a href={pr_url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 hover:underline">
            {pr_url} <ExternalLink className="size-3" aria-hidden />
          </a>
          {session_id && (
            <span title="Continue this session in a terminal">
              <code className="font-mono">
                cd {cwd} && claude --resume {session_id}
              </code>
            </span>
          )}
        </p>
        <RereviewSchedule chat={chat.data} />
      </div>

      <div className="flex flex-col gap-3">
        {groupTools(items).map((group, i) =>
          Array.isArray(group) ? <ToolRun key={i} tools={group} /> : <ChatItem key={i} item={group} />,
        )}
        {busy && (
          <p className="flex items-center gap-2 text-sm text-muted-foreground">
            <Loader2 className="size-4 animate-spin" aria-hidden /> Claude is working…
          </p>
        )}
        <div ref={bottom} />
      </div>

      <form onSubmit={submit} className="sticky bottom-0 flex items-end gap-2 bg-background py-3">
        <Textarea
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={onKey}
          placeholder={busy ? 'Wait for Claude to finish…' : 'Ask a follow-up (Enter to send, Shift+Enter for a new line)'}
          className="max-h-48"
        />
        {busy ? (
          <Button type="button" variant="outline" onClick={() => stop.mutate()} disabled={stop.isPending}>
            <Square className="size-4" aria-hidden /> Stop
          </Button>
        ) : (
          <Button type="submit" disabled={!draft.trim() || send.isPending}>
            Send
          </Button>
        )}
      </form>
    </div>
  )
}

// Pairs, not an object: numeric-looking keys would sort ahead of 'off'.
const SCHEDULES: [string, string][] = [
  ['off', 'Off'],
  ['2', 'Every 2 hours'],
  ['4', 'Every 4 hours'],
  ['8', 'Every 8 hours'],
  ['24', 'Every day'],
]

/** Re-run /pr-review on new commits until the PR is approved, merged or closed. */
function RereviewSchedule({ chat }: { chat: ReviewChat }) {
  const qc = useQueryClient()
  const save = useMutation({
    mutationFn: (hours: number | null) => api.scheduleReviewChat(chat.id, hours),
    onSuccess: (data) => {
      qc.setQueryData(['review-chat', chat.id], data)
      qc.invalidateQueries({ queryKey: ['review-chats'] })
    },
    onError: (e) => toast.error(e.message),
  })
  const value = chat.rereview_hours ? String(chat.rereview_hours) : 'off'
  return (
    <div className="mt-2 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
      <Clock className="size-3.5" aria-hidden />
      <span>Re-review</span>
      <Select
        value={value}
        onValueChange={(v) => v && v !== value && save.mutate(v === 'off' ? null : Number(v))}
        disabled={save.isPending}
      >
        <SelectTrigger size="sm" className="w-36" aria-label="Re-review schedule">
          <SelectValue>{SCHEDULES.find(([v]) => v === value)?.[1]}</SelectValue>
        </SelectTrigger>
        <SelectContent>
          {SCHEDULES.map(([v, label]) => (
            <SelectItem key={v} value={v}>
              {label}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      <span>
        {chat.next_rereview_at
          ? `next check ${formatDateTime(chat.next_rereview_at)}; only when there are new commits, until approved, merged or closed`
          : 'off: turn it on to re-review new commits until the PR is approved'}
      </span>
      {chat.schedule_note && <span className="w-full pl-5">Last: {chat.schedule_note}</span>}
    </div>
  )
}

function BackLink() {
  return (
    <Link to="/reviews" className="inline-flex w-fit items-center gap-1 text-sm text-muted-foreground hover:text-foreground">
      <ArrowLeft className="size-4" aria-hidden /> Reviews
    </Link>
  )
}

/** Consecutive tool calls collapse into one expandable line. */
function groupTools(items: ReviewChatItem[]): (ReviewChatItem | string[])[] {
  const out: (ReviewChatItem | string[])[] = []
  for (const item of items) {
    const last = out.at(-1)
    if (item.kind !== 'tool') out.push(item)
    else if (Array.isArray(last)) last.push(item.text)
    else out.push([item.text])
  }
  return out
}

function ToolRun({ tools }: { tools: string[] }) {
  return (
    <details className="text-xs text-muted-foreground">
      <summary className="flex cursor-pointer items-center gap-2">
        <Wrench className="size-3 shrink-0" aria-hidden />
        {tools.length === 1 ? tools[0] : `${tools.length} tool calls · ${tools.at(-1)}`}
      </summary>
      <ul className="mt-1 flex flex-col gap-1 border-l pl-4 font-mono">
        {tools.map((t, i) => (
          <li key={i} className="truncate">
            {t}
          </li>
        ))}
      </ul>
    </details>
  )
}

function ChatItem({ item }: { item: ReviewChatItem }) {
  if (item.kind === 'error') {
    return (
      <p className="flex items-center gap-2 rounded-lg bg-destructive/10 px-3 py-2 text-sm text-destructive">
        <TriangleAlert className="size-4 shrink-0" aria-hidden /> {item.text}
      </p>
    )
  }
  return (
    <div
      className={cn(
        'rounded-xl px-4 py-3 text-sm',
        item.kind === 'user' ? 'ml-auto max-w-[80%] bg-primary/15' : 'border bg-card text-card-foreground shadow-xs',
      )}
    >
      {item.kind === 'user' ? <p className="whitespace-pre-wrap">{item.text}</p> : <ChatMarkdown text={item.text} />}
    </div>
  )
}

function ChatMarkdown({ text }: { text: string }) {
  return (
    <div className="chat-markdown">
      <Markdown
        remarkPlugins={[remarkGfm]}
        components={{ a: ({ node: _node, ...props }) => <a {...props} target="_blank" rel="noreferrer" /> }}
      >
        {text}
      </Markdown>
    </div>
  )
}
