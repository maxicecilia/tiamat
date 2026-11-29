import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowLeft, BadgeCheck, CircleCheck, Clock, ExternalLink, Loader2, MessageSquarePlus, Square, TriangleAlert, Wrench } from 'lucide-react'
import { type FormEvent, type KeyboardEvent, useEffect, useRef, useState } from 'react'
import Markdown from 'react-markdown'
import { Link, useParams } from 'react-router-dom'
import remarkGfm from 'remark-gfm'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Skeleton } from '@/components/ui/skeleton'
import { Textarea } from '@/components/ui/textarea'
import { api, type ReviewChat, type ReviewChatItem } from '@/lib/api'
import { formatDateTime } from '@/lib/time'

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
  const groups = groupTools(items)
  return (
    <div className="mx-auto flex max-w-4xl flex-col gap-4">
      <div className="flex flex-col gap-1">
        <BackLink />
        <h1 className="text-lg font-semibold">{title || 'PR review'}</h1>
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
        <div className="flex flex-wrap items-start justify-between gap-2">
          <RereviewSchedule chat={chat.data} />
          <ApproveDialog chat={chat.data} />
        </div>
      </div>

      <div className="flex flex-col gap-3">
        {groups.map((group, i) =>
          Array.isArray(group) ? (
            <ToolRun key={i} tools={group} />
          ) : (
            <ChatItem key={i} item={group} chatId={id} prUrl={pr_url} streaming={busy && i === groups.length - 1} />
          ),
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

type ChatItemProps = { item: ReviewChatItem; chatId: string; prUrl: string; streaming: boolean }

function ChatItem({ item, chatId, prUrl, streaming }: ChatItemProps) {
  if (item.kind === 'error') {
    return (
      <p className="flex items-center gap-2 rounded-lg bg-destructive/10 px-3 py-2 text-sm text-destructive">
        <TriangleAlert className="size-4 shrink-0" aria-hidden /> {item.text}
      </p>
    )
  }
  if (item.kind === 'posted' || item.kind === 'approved') {
    return (
      <p className="flex items-center gap-2 text-xs text-emerald-600 dark:text-emerald-400">
        <CircleCheck className="size-3.5 shrink-0" aria-hidden />
        {item.kind === 'approved' ? 'You approved the PR' : 'You posted a comment on the PR'} ·
        <a href={item.text} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 hover:underline">
          view on GitHub <ExternalLink className="size-3" aria-hidden />
        </a>
      </p>
    )
  }
  if (item.kind === 'user') {
    return (
      <div className="ml-auto max-w-[80%] rounded-xl bg-primary/15 px-3.5 py-2.5 text-sm">
        <p className="whitespace-pre-wrap">{item.text}</p>
      </div>
    )
  }
  return (
    <div className="rounded-xl border bg-card px-3.5 py-2.5 text-card-foreground shadow-xs">
      <ChatMarkdown text={item.text} />
      {!streaming && item.text.trim() && (
        <div className="mt-2 flex justify-end border-t border-dashed pt-2">
          <PostCommentDialog chatId={chatId} prUrl={prUrl} text={item.text} />
        </div>
      )}
    </div>
  )
}

/** Approve on GitHub, pinned to the head commit you saw here. You click it; Claude can't. */
function ApproveDialog({ chat }: { chat: ReviewChat }) {
  const qc = useQueryClient()
  const [open, setOpen] = useState(false)
  const [body, setBody] = useState('')
  const pr = useQuery({
    queryKey: ['review-chat-pr', chat.id],
    queryFn: () => api.reviewChatPr(chat.id),
    enabled: open,
    staleTime: 0,
  })
  const approve = useMutation({
    mutationFn: (sha: string) => api.approveReviewChatPr(chat.id, sha, body),
    onSuccess: (data) => {
      qc.setQueryData(['review-chat', chat.id], data)
      qc.invalidateQueries({ queryKey: ['review-chats'] })
      qc.invalidateQueries({ queryKey: ['pr-queue'] })
      toast.success('PR approved')
      setOpen(false)
    },
    onError: (e) => toast.error('Could not approve', { description: e.message }),
  })
  const state = pr.data
  const blocked = state && (state.state !== 'open' ? `The PR is ${state.state}.` : null)
  const unreviewed = state && chat.reviewed_sha && state.head_sha !== chat.reviewed_sha
  return (
    <>
      <Button
        size="sm"
        variant="outline"
        onClick={() => {
          setBody('')
          setOpen(true)
        }}
      >
        <BadgeCheck aria-hidden /> Approve PR
      </Button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="sm:max-w-lg">
          <DialogHeader>
            <DialogTitle>Approve this PR?</DialogTitle>
            <DialogDescription>
              Submitted as your GitHub token's user on{' '}
              <span className="font-mono">{chat.pr_url.replace('https://github.com/', '')}</span>.
            </DialogDescription>
          </DialogHeader>
          {pr.isPending ? (
            <Skeleton className="h-16" />
          ) : pr.isError ? (
            <p className="text-sm text-destructive">{pr.error.message}</p>
          ) : (
            state && (
              <div className="flex flex-col gap-2 text-sm">
                <p>
                  Approving commit <code className="font-mono">{state.head_sha.slice(0, 7)}</code>
                  {state.draft && ' (draft PR)'}. If new commits land before you click, the approval is refused.
                </p>
                {state.approved_by.length > 0 && (
                  <p className="text-muted-foreground">Already approved by {state.approved_by.join(', ')}.</p>
                )}
                {state.changes_requested_by.length > 0 && (
                  <p className="text-muted-foreground">Changes requested by {state.changes_requested_by.join(', ')}.</p>
                )}
                {unreviewed && (
                  <p className="flex items-start gap-2 rounded-lg bg-amber-500/10 px-3 py-2 text-amber-700 dark:text-amber-300">
                    <TriangleAlert className="mt-0.5 size-4 shrink-0" aria-hidden />
                    Claude last reviewed {chat.reviewed_sha?.slice(0, 7)}; the PR has newer commits it hasn't seen.
                  </p>
                )}
                {blocked && <p className="text-destructive">{blocked}</p>}
                <Textarea
                  value={body}
                  onChange={(e) => setBody(e.target.value)}
                  placeholder="Optional comment"
                  aria-label="Approval comment"
                  className="min-h-20"
                />
              </div>
            )
          )}
          <DialogFooter>
            <Button variant="outline" onClick={() => setOpen(false)}>
              Cancel
            </Button>
            <Button disabled={!state || !!blocked || approve.isPending} onClick={() => state && approve.mutate(state.head_sha)}>
              {approve.isPending ? 'Approving…' : 'Approve'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  )
}

/** You review and edit the text, then post it yourself; Claude never posts to GitHub. */
function PostCommentDialog({ chatId, prUrl, text }: { chatId: string; prUrl: string; text: string }) {
  const qc = useQueryClient()
  const [open, setOpen] = useState(false)
  const [body, setBody] = useState(text)
  const post = useMutation({
    mutationFn: () => api.postReviewComment(chatId, body.trim()),
    onSuccess: (data) => {
      qc.setQueryData(['review-chat', chatId], data)
      toast.success('Comment posted on the PR')
      setOpen(false)
    },
    onError: (e) => toast.error('Could not post the comment', { description: e.message }),
  })
  return (
    <>
      <Button
        size="xs"
        variant="ghost"
        onClick={() => {
          setBody(text)
          setOpen(true)
        }}
      >
        <MessageSquarePlus className="size-3" aria-hidden /> Post as comment
      </Button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="sm:max-w-2xl">
          <DialogHeader>
            <DialogTitle>Post a comment on the PR?</DialogTitle>
            <DialogDescription>
              Edit it first if you like. It's posted as your GitHub token's user on{' '}
              <span className="font-mono">{prUrl.replace('https://github.com/', '')}</span>, visible to everyone with access.
            </DialogDescription>
          </DialogHeader>
          <Textarea
            value={body}
            onChange={(e) => setBody(e.target.value)}
            className="max-h-[50vh] min-h-48 font-mono text-xs"
            aria-label="Comment"
          />
          <DialogFooter>
            <Button variant="outline" onClick={() => setOpen(false)}>
              Cancel
            </Button>
            <Button disabled={!body.trim() || post.isPending} onClick={() => post.mutate()}>
              {post.isPending ? 'Posting…' : 'Post to PR'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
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
