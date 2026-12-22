import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  type TooltipContentProps,
  XAxis,
  YAxis,
} from 'recharts'
import type { NameType, ValueType } from 'recharts/types/component/DefaultTooltipContent'
import { useTeamColors } from '@/hooks/useTeamColors'
import { cn } from '@/lib/utils'

/** One x position: a month or a day, with each team's value there. */
export type TeamPoint = {
  key: string
  /** Axis label, e.g. "Oct". */
  label: string
  /** Tooltip heading, e.g. "October 2026". */
  longLabel: string
  /** Still running (the current month): drawn lighter, marked "so far". */
  partial?: boolean
  values: Record<string, number | null>
}

const tick = { fill: 'var(--viz-muted)', fontSize: 11 }

type Props = {
  points: TeamPoint[]
  teams: string[]
  /** Bars for counts per month; lines for trends and daily series. One point always draws bars. */
  kind: 'bar' | 'line'
  format: (v: number) => string
  axisFormat?: (v: number) => string
  /** What the values are, for the tooltip and screen readers, e.g. "deploys". */
  unit: string
  integer?: boolean
  height?: number
  /** Colours for series that aren't teams (e.g. an overall line); teams use their slot. */
  colors?: Record<string, string>
  /** Called with a point's key when it is clicked. */
  onSelect?: (key: string) => void
}

/** One series per team in the same chart, with a legend and a per-team tooltip. */
export function TeamChart({
  points,
  teams,
  kind,
  format,
  axisFormat = format,
  unit,
  integer = false,
  height = 220,
  colors,
  onSelect,
}: Props) {
  const teamColor = useTeamColors()
  const colorOf = (series: string) => colors?.[series] ?? teamColor(series)
  const select = onSelect
    ? (state: { activeTooltipIndex?: number | string | null }) => {
        const point = points[Number(state.activeTooltipIndex)]
        if (state.activeTooltipIndex != null && point) onSelect(point.key)
      }
    : undefined
  const rows = points.map((p) => ({ ...p.values, name: p.partial ? `${p.label}*` : p.label, point: p }))
  const asBars = kind === 'bar' || points.length === 1
  const dense = points.length > 20
  const summary = `${unit} by team: ${teams
    .map((t) => `${t} ${points.map((p) => `${p.longLabel} ${p.values[t] == null ? 'no data' : format(p.values[t] as number)}`).join(', ')}`)
    .join('; ')}`

  const axes = (
    <>
      <CartesianGrid vertical={false} stroke="var(--viz-grid)" strokeWidth={1} />
      <XAxis
        dataKey="name"
        tick={tick}
        tickLine={false}
        axisLine={{ stroke: 'var(--viz-axis)' }}
        minTickGap={dense ? 24 : 4}
      />
      <YAxis
        tick={tick}
        tickLine={false}
        axisLine={false}
        width={40}
        allowDecimals={!integer}
        tickFormatter={(v: number) => axisFormat(v)}
      />
      <Tooltip
        cursor={asBars ? { fill: 'var(--viz-grid)', opacity: 0.5 } : { stroke: 'var(--viz-axis)' }}
        content={(p) => <TeamTooltip {...p} teams={teams} colorOf={colorOf} format={format} unit={unit} />}
      />
    </>
  )

  return (
    <div className="flex flex-col gap-2">
      <ul className="flex flex-wrap gap-x-3 gap-y-1 text-xs text-muted-foreground" aria-label="Teams">
        {teams.map((t) => (
          <li key={t} className="inline-flex items-center gap-1.5">
            <span
              className={asBars ? 'size-2.5 rounded-sm' : 'h-0.5 w-3 rounded-full'}
              style={{ background: colorOf(t) }}
              aria-hidden
            />
            {t}
          </li>
        ))}
      </ul>
      <div role="img" aria-label={summary} className={cn(onSelect && 'cursor-pointer')}>
        <ResponsiveContainer width="100%" height={height}>
          {asBars ? (
            <BarChart
              data={rows}
              margin={{ top: 8, right: 8, bottom: 0, left: 0 }}
              barGap={2}
              barCategoryGap="20%"
              accessibilityLayer
              onClick={select}
            >
              {axes}
              {teams.map((t) => (
                <Bar key={t} dataKey={t} name={t} maxBarSize={18} radius={[4, 4, 0, 0]} isAnimationActive={false}>
                  {rows.map((r) => (
                    <Cell key={r.point.key} fill={colorOf(t)} fillOpacity={r.point.partial ? 0.5 : 1} />
                  ))}
                </Bar>
              ))}
            </BarChart>
          ) : (
            <LineChart data={rows} margin={{ top: 8, right: 8, bottom: 0, left: 0 }} accessibilityLayer onClick={select}>
              {axes}
              {teams.map((t) => (
                <Line
                  key={t}
                  dataKey={t}
                  name={t}
                  stroke={colorOf(t)}
                  strokeWidth={2}
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  connectNulls
                  isAnimationActive={false}
                  dot={dense ? false : { r: 4, fill: colorOf(t), stroke: 'var(--card)', strokeWidth: 2 }}
                  activeDot={{ r: 5, fill: colorOf(t), stroke: 'var(--card)', strokeWidth: 2 }}
                />
              ))}
            </LineChart>
          )}
        </ResponsiveContainer>
      </div>
    </div>
  )
}

function TeamTooltip({
  active,
  payload,
  teams,
  colorOf,
  format,
  unit,
}: TooltipContentProps<ValueType, NameType> & {
  teams: string[]
  colorOf: (team: string) => string
  format: (v: number) => string
  unit: string
}) {
  if (!active || !payload?.length) return null
  const point = (payload[0].payload as { point: TeamPoint }).point
  return (
    <div className="rounded-md border bg-popover px-3 py-2 text-xs shadow-md">
      <div className="mb-1 text-muted-foreground">
        {point.longLabel}
        {point.partial && ' (so far)'} · {unit}
      </div>
      {teams.map((t) => {
        const v = point.values[t]
        return (
          <div key={t} className="flex items-center gap-2">
            <span className="h-0.5 w-3 rounded-full" style={{ background: colorOf(t) }} aria-hidden />
            <span className="min-w-10 font-semibold text-foreground tabular-nums">{v == null ? '—' : format(v)}</span>
            <span className="text-muted-foreground">{t}</span>
          </div>
        )
      })}
    </div>
  )
}
