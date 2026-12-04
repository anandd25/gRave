import { useEffect, useRef, useState } from 'react'
import { formatTime } from '../lib/audio'

const EXPORTS = [
  ['all', 'Full mix', 'Beat and vocal together'],
  ['beat', 'Beat only', 'Instrumental, no vocal'],
  ['vocal', 'Vocal only', 'With its reverb'],
]

function ExportMenu({ disabled, exporting, onExport }) {
  const [open, setOpen] = useState(false)
  const ref = useRef(null)

  useEffect(() => {
    if (!open) return undefined
    const close = (e) => { if (!ref.current?.contains(e.target)) setOpen(false) }
    const esc = (e) => e.key === 'Escape' && setOpen(false)
    window.addEventListener('pointerdown', close)
    window.addEventListener('keydown', esc)
    return () => {
      window.removeEventListener('pointerdown', close)
      window.removeEventListener('keydown', esc)
    }
  }, [open])

  return (
    <div ref={ref} className="relative">
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        disabled={disabled || exporting}
        aria-haspopup="menu"
        aria-expanded={open}
        className="rounded border border-spirit px-4 py-2 text-sm font-bold uppercase tracking-wider text-spirit hover:bg-spirit/10 disabled:opacity-30 focus-visible:outline-2 focus-visible:outline-ecto"
      >
        {exporting ? 'Exporting…' : '⬇ Export'}
      </button>
      {open && (
        <ul role="menu" className="absolute left-0 top-full z-30 mt-1 w-56 rounded border border-spirit/40 bg-tomb p-1 shadow-xl">
          {EXPORTS.map(([id, label, hint]) => (
            <li key={id} role="none">
              <button
                type="button"
                role="menuitem"
                onClick={() => { setOpen(false); onExport(id) }}
                className="w-full rounded px-3 py-2 text-left hover:bg-spirit/15 focus-visible:outline-2 focus-visible:outline-ecto"
              >
                <span className="block text-sm font-semibold text-bone">{label} (.wav)</span>
                <span className="block text-[11px] text-bone/50">{hint}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

export default function Transport({ playing, time, duration, disabled, status, onPlay, onStop, exporting, onExport }) {
  const base =
    'rounded border px-4 py-2 text-sm font-bold uppercase tracking-wider focus-visible:outline-2 focus-visible:outline-ecto'
  return (
    <div className="flex items-center gap-3 rounded-lg border border-spirit/30 bg-tomb p-3">
      <button
        type="button"
        onClick={onPlay}
        disabled={disabled}
        className={`${base} border-ecto text-ecto hover:bg-ecto/10 disabled:opacity-30`}
      >
        {playing ? 'Restart' : 'Raise'}
      </button>
      <button
        type="button"
        onClick={onStop}
        disabled={!playing}
        className={`${base} border-blood text-blood hover:bg-blood/10 disabled:opacity-30`}
      >
        Bury
      </button>
      {onExport && <ExportMenu disabled={disabled} exporting={exporting} onExport={onExport} />}
      <span className="text-xs text-spirit" role="status">{status}</span>
      <output className="ml-auto text-2xl text-ecto glow-ecto tabular-nums" aria-label="Playback time">
        {formatTime(time)} <span className="text-sm text-bone/40">/ {formatTime(duration)}</span>
      </output>
    </div>
  )
}
