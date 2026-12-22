import { useMutation, useQueryClient } from '@tanstack/react-query'
import { GitMerge } from 'lucide-react'
import { useState } from 'react'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { api, type MergeMethod, type QueuePr } from '@/lib/api'

const METHOD_LABEL: Record<MergeMethod, string> = {
  merge: 'Merge commit',
  squash: 'Squash and merge',
  rebase: 'Rebase and merge',
}

const MERGEABLE = new Set(['clean', 'unstable', 'has_hooks'])

/** Why the PR cannot be merged right now, or null when it can. */
function disabledReason(pr: QueuePr): string | null {
  const state = pr.mergeable_state
  if (state === 'draft') return 'Draft PR'
  if (state === 'dirty') return 'Has conflicts'
  if (state === 'blocked') return 'Blocked by branch protection'
  if (state === 'behind') return 'Branch is behind base'
  if (state === null || state === 'unknown') return 'GitHub is still computing; refresh'
  if (!MERGEABLE.has(state)) return `Not mergeable (${state})`
  if (pr.allowed_methods.length === 0) return pr.merge_disabled_reason ?? 'No merge method allowed'
  return null
}

/** Merge button for an approved PR, with a method picker limited to what the repo allows. */
export function MergePrDialog({ pr }: { pr: QueuePr }) {
  const qc = useQueryClient()
  const [open, setOpen] = useState(false)
  const [method, setMethod] = useState<MergeMethod>(pr.allowed_methods[0] ?? 'merge')
  const reason = disabledReason(pr)
  const chosen = pr.allowed_methods.includes(method) ? method : pr.allowed_methods[0]

  const merge = useMutation({
    mutationFn: () => api.mergePullRequest(pr.project_id, pr.number, pr.head_sha, chosen),
    onSuccess: () => {
      toast.success(`Merged PR #${pr.number}`, { description: pr.repo })
      setOpen(false)
    },
    onError: (e) => toast.error(`Could not merge PR #${pr.number}`, { description: e.message }),
    // A merged release-flow PR also changes the Deploys page's pending commits.
    onSettled: () => {
      qc.invalidateQueries({ queryKey: ['pr-queue'] })
      qc.invalidateQueries({ queryKey: ['pending'] })
    },
  })

  return (
    <>
      <Button size="sm" variant="outline" disabled={!!reason} title={reason ?? 'Merge this PR'} onClick={() => setOpen(true)}>
        <GitMerge />
        Merge
      </Button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Merge PR #{pr.number}?</DialogTitle>
            <DialogDescription>
              {pr.head} → {pr.base} in {pr.repo}. Approved by {pr.approved_by.join(', ')}.
            </DialogDescription>
          </DialogHeader>
          {pr.release_flow && pr.allowed_methods.length === 1 && pr.allowed_methods[0] === 'merge' ? (
            <p className="text-sm">Merge commit only (release flow)</p>
          ) : (
            <div className="flex flex-col gap-2" role="radiogroup" aria-label="Merge method">
              {pr.allowed_methods.map((m) => (
                <label key={m} className="flex items-center gap-2 text-sm">
                  <input type="radio" name={`method-${pr.project_id}-${pr.number}`} checked={chosen === m} onChange={() => setMethod(m)} />
                  {METHOD_LABEL[m]}
                </label>
              ))}
            </div>
          )}
          <DialogFooter>
            <Button variant="outline" onClick={() => setOpen(false)}>
              Cancel
            </Button>
            <Button disabled={!chosen || merge.isPending} onClick={() => merge.mutate()}>
              {merge.isPending ? 'Merging…' : 'Merge'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  )
}
