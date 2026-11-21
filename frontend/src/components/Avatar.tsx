import { useState } from 'react'
import { cn } from '@/lib/utils'

const COLORS = ['bg-indigo-500', 'bg-sky-500', 'bg-emerald-500', 'bg-amber-500', 'bg-rose-500', 'bg-violet-500', 'bg-pink-500', 'bg-teal-500']

/** A GitHub user's avatar; falls back to coloured initials when the image can't load (bots, offline). */
export function Avatar({ login, size = 20, className }: { login: string; size?: number; className?: string }) {
  const [failed, setFailed] = useState(false)
  const style = { width: size, height: size }
  const ring = 'shrink-0 rounded-full ring-2 ring-card'
  if (!failed) {
    return (
      <img
        src={`https://github.com/${encodeURIComponent(login)}.png?size=${size * 2}`}
        alt=""
        title={login}
        style={style}
        className={cn(ring, 'bg-muted', className)}
        onError={() => setFailed(true)}
      />
    )
  }
  const color = COLORS[[...login].reduce((sum, c) => sum + c.charCodeAt(0), 0) % COLORS.length]
  return (
    <span
      title={login}
      style={{ ...style, fontSize: Math.max(8, size * 0.4) }}
      className={cn(ring, color, 'inline-flex items-center justify-center font-semibold text-white', className)}
    >
      {login.replace(/\[bot\]$/, '').slice(0, 2).toUpperCase()}
    </span>
  )
}

export function AvatarStack({ logins, size = 20 }: { logins: string[]; size?: number }) {
  return (
    <span className="inline-flex -space-x-1.5">
      {logins.map((l) => (
        <Avatar key={l} login={l} size={size} />
      ))}
    </span>
  )
}
