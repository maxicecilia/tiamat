import { TriangleAlert } from 'lucide-react'
import type { SyncRun } from '@/lib/api'
import { formatDateTime, timeAgo } from '@/lib/time'

/** Stays on screen while the latest refresh of this data is a failed one. */
export function SyncFailedNote({ run, label }: { run: SyncRun | null | undefined; label: string }) {
  if (run?.status !== 'error') return null
  const when = run.finished_at ?? run.started_at
  const errors = Object.entries(run.details.errors ?? {})
    .slice(0, 3)
    .map(([k, e]) => (k === 'sync' ? e : `${k}: ${e}`))
    .join('; ')
  return (
    <div role="status" className="flex gap-2 rounded-lg border border-destructive/40 bg-destructive/5 p-3 text-sm">
      <TriangleAlert className="mt-0.5 size-4 shrink-0 text-destructive" aria-hidden />
      <span>
        <span title={formatDateTime(when)}>
          {label} failed {timeAgo(when)}
        </span>
        {errors && `: ${errors}`}
      </span>
    </div>
  )
}
