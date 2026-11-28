import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Clock, ExternalLink, Loader2, Sparkles, Trash2 } from 'lucide-react'
import { type FormEvent, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Skeleton } from '@/components/ui/skeleton'
import { api } from '@/lib/api'
import { timeAgo } from '@/lib/time'

/** The blue head: Claude reviews of PRs, run on your own Claude Code login. */
export default function ReviewsPage() {
  const navigate = useNavigate()
  const qc = useQueryClient()
  const [url, setUrl] = useState('')
  const chats = useQuery({
    queryKey: ['review-chats'],
    queryFn: api.reviewChats,
    refetchInterval: (q) =>
      q.state.data?.some((c) => c.busy) ? 3000 : q.state.data?.some((c) => c.rereview_hours) ? 60_000 : false,
  })
  const start = useMutation({
    mutationFn: (prUrl: string) => api.startReviewChat(prUrl, ''),
    onSuccess: (chat) => navigate(`/reviews/${chat.id}`),
    onError: (e) => toast.error(e.message),
  })

  const remove = useMutation({
    mutationFn: api.deleteReviewChat,
    onSuccess: () => qc.invalidateQueries({ queryKey: ['review-chats'] }),
    onError: (e) => toast.error(e.message),
  })

  const submit = (e: FormEvent) => {
    e.preventDefault()
    const prUrl = url.trim()
    if (prUrl) start.mutate(prUrl)
  }

  return (
    <div className="flex flex-col gap-6">
      <div>
        <h1 className="text-2xl font-semibold">Reviews</h1>
        <p className="text-sm text-muted-foreground">
          Claude runs <code className="font-mono">/pr-review</code> on a PR and briefs you; ask follow-ups in the chat. It reads
          only, and posts nothing.
        </p>
      </div>

      <form onSubmit={submit} className="flex max-w-2xl gap-2">
        <Input
          value={url}
          onChange={(e) => setUrl(e.target.value)}
          placeholder="https://github.com/owner/repo/pull/123"
          aria-label="Pull request URL"
        />
        <Button type="submit" disabled={!url.trim() || start.isPending}>
          <Sparkles className="size-4" aria-hidden /> Review
        </Button>
      </form>

      {chats.isPending ? (
        <Skeleton className="h-24 w-full" />
      ) : chats.isError ? (
        <p className="text-sm text-destructive">{chats.error.message}</p>
      ) : chats.data.length === 0 ? (
        <p className="rounded-xl border border-dashed p-4 text-sm text-muted-foreground">
          No reviews yet. Paste a PR above, or use <span className="font-medium">Review with Claude</span> on a card in the PR
          Queue. Reviews are kept until the API restarts.
        </p>
      ) : (
        <div className="flex flex-col gap-3">
          {chats.data.map((chat) => (
            <Link
              key={chat.id}
              to={`/reviews/${chat.id}`}
              className="rounded-xl border bg-card p-4 text-card-foreground shadow-xs hover:bg-muted/40"
            >
              <div className="flex items-start justify-between gap-3">
                <span className="font-semibold">{chat.title || chat.pr_url}</span>
                <span className="flex shrink-0 items-center gap-2 text-xs text-muted-foreground">
                  {chat.rereview_hours && (
                    <span className="inline-flex items-center gap-1" title="Re-reviews new commits until approved">
                      <Clock className="size-3" aria-hidden /> every {chat.rereview_hours}h
                    </span>
                  )}
                  {chat.busy ? (
                    <span className="inline-flex items-center gap-1">
                      <Loader2 className="size-3 animate-spin" aria-hidden /> working
                    </span>
                  ) : (
                    timeAgo(chat.created_at)
                  )}
                  <Button
                    size="icon-xs"
                    variant="ghost"
                    title="Delete this review"
                    aria-label="Delete this review"
                    disabled={remove.isPending}
                    onClick={(e) => {
                      e.preventDefault()
                      remove.mutate(chat.id)
                    }}
                  >
                    <Trash2 aria-hidden />
                  </Button>
                </span>
              </div>
              <span className="mt-0.5 inline-flex items-center gap-1 text-xs text-muted-foreground">
                {chat.pr_url} <ExternalLink className="size-3" aria-hidden />
              </span>
              {chat.preview && <p className="mt-2 line-clamp-2 text-sm text-muted-foreground">{chat.preview}</p>}
            </Link>
          ))}
        </div>
      )}
    </div>
  )
}
