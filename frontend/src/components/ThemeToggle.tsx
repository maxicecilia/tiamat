import { ChevronDown, Monitor, Moon, Sun } from 'lucide-react'
import { useState } from 'react'
import { SKINS, type Theme, useTheme } from '@/lib/theme'
import { cn } from '@/lib/utils'

const modes: { value: Theme; label: string; icon: typeof Sun }[] = [
  { value: 'light', label: 'Light', icon: Sun },
  { value: 'dark', label: 'Dark', icon: Moon },
  { value: 'system', label: 'System', icon: Monitor },
]

function Swatch({ colors }: { colors: string[] }) {
  return (
    <span className="flex shrink-0 -space-x-1" aria-hidden>
      {colors.slice(0, 3).map((c) => (
        <span key={c} className="size-3 rounded-full ring-1 ring-black/40" style={{ background: c }} />
      ))}
    </span>
  )
}

/** Skin picker (collapsed to the current skin until opened) plus light/dark mode for the boring skin. */
export function ThemeToggle() {
  const { theme, setTheme, skin, setSkin } = useTheme()
  // Always starts collapsed; picking a skin collapses it again.
  const [open, setOpen] = useState(false)
  const current = SKINS.find((s) => s.value === skin) ?? SKINS[0]
  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-col gap-0.5">
        <button
          aria-expanded={open}
          aria-controls="skin-list"
          onClick={() => setOpen((o) => !o)}
          className="flex items-center gap-2 rounded-md px-1.5 py-1 text-left text-xs text-foreground hover:bg-sidebar-accent"
          title="Change theme"
        >
          <span className="text-[10px] font-medium tracking-wider text-muted-foreground uppercase">Theme</span>
          <Swatch colors={current.swatch} />
          <span className="min-w-0 flex-1 truncate">{current.label}</span>
          <ChevronDown className={cn('size-3.5 text-muted-foreground transition-transform', open && 'rotate-180')} />
        </button>
        {open && (
          <div id="skin-list" role="group" aria-label="Skin" className="flex flex-col gap-0.5">
            {SKINS.filter((s) => s.value !== skin).map((s) => (
              <button
                key={s.value}
                onClick={() => {
                  setSkin(s.value)
                  setOpen(false)
                }}
                className="flex items-center gap-2 rounded-md px-1.5 py-1 text-left text-xs text-muted-foreground hover:bg-sidebar-accent hover:text-foreground"
              >
                <Swatch colors={s.swatch} />
                {s.label}
              </button>
            ))}
          </div>
        )}
      </div>
      {skin === 'boring' && (
        <div role="radiogroup" aria-label="Mode" className="flex rounded-md border p-0.5">
          {modes.map(({ value, label, icon: Icon }) => (
            <button
              key={value}
              role="radio"
              aria-checked={theme === value}
              aria-label={label}
              title={label}
              onClick={() => setTheme(value)}
              className={cn(
                'flex flex-1 items-center justify-center rounded-sm py-1 text-muted-foreground hover:text-foreground',
                theme === value && 'bg-sidebar-accent text-foreground',
              )}
            >
              <Icon className="size-3.5" />
            </button>
          ))}
        </div>
      )}
    </div>
  )
}
