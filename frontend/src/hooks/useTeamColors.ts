import { useQuery } from '@tanstack/react-query'
import { api } from '@/lib/api'

const SLOTS = 8

/**
 * Colour per team: categorical slots in a fixed order over *all* teams (alphabetical),
 * so a team keeps its colour on every chart and when other teams have no data.
 */
export function useTeamColors() {
  const { data } = useQuery({ queryKey: ['teams'], queryFn: api.teams })
  const order = (data ?? []).map((t) => t.name).sort()
  return (team: string) => {
    const i = order.indexOf(team)
    return `var(--viz-cat-${((i < 0 ? order.length : i) % SLOTS) + 1})`
  }
}
