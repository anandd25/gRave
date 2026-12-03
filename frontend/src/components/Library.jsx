import { useEffect, useMemo, useRef, useState } from 'react'
import { addBlockedReason, canApply } from '../lib/plan'

const ROLES = ['all', 'bass', 'drums', 'melody', 'chords', 'texture', 'fx']
const SOURCES = [['all', 'All'], ['builtin', 'gRave'], ['user', 'Mine']]
const KIND_LABEL = { hits: 'hits', melodic: 'notes', chords: 'chords', sustained: 'sustained' }

function PresetRow({ preset, arr, selected, busy, onPreview, onAdd, onApply, onDelete }) {
  const addBlocked = arr ? addBlockedReason(arr, preset) : 'Add a vocal first.'
  const applyOk = arr && selected && canApply(preset, selected)
  const applyBlocked = !selected ? '' : !applyOk ? `${selected.name} plays ${selected.kind}, this preset plays ${preset.kind}.`
    : addBlockedReason(arr, preset, selected)
  const btn = 'rounded border px-2 py-0.5 text-[11px] disabled:opacity-30 focus-visible:outline-2 focus-visible:outline-ecto'

  return (
    <li className="rounded border border-spirit/20 bg-crypt/60 p-2">
      <div className="flex items-start gap-2">
        <span className="mt-1 h-3 w-3 shrink-0 rounded-full" style={{ background: preset.color }} aria-hidden="true" />
        <div className="min-w-0 flex-1">
          <p className="truncate text-sm font-semibold">
            {preset.patch && <span aria-hidden="true">✦ </span>}
            {preset.name}
            {preset.patch && <span className="sr-only"> (custom synth)</span>}
          </p>
          <p className="text-[10px] uppercase tracking-wider text-bone/40">
            {preset.role} · {KIND_LABEL[preset.kind]}{!preset.builtin && ' · mine'}
          </p>
          {preset.description && <p className="mt-0.5 line-clamp-2 text-[11px] text-bone/60">{preset.description}</p>}
        </div>
      </div>
      <div className="mt-2 flex flex-wrap gap-1">
        <button type="button" onClick={() => onPreview(preset)} disabled={busy}
          aria-label={`Preview ${preset.name}`}
          className={`${btn} border-spirit/50 text-spirit hover:bg-spirit/10`}>▶ Preview</button>
        <button type="button" onClick={() => onAdd(preset)} disabled={busy || !!addBlocked} title={addBlocked || 'Add as a new instrument'}
          aria-label={`Add ${preset.name} to the beat`}
          className={`${btn} border-ecto/60 text-ecto hover:bg-ecto/10`}>+ Add</button>
        {selected && (
          <button type="button" onClick={() => onApply(preset)} disabled={busy || !!applyBlocked}
            title={applyBlocked || `Replace ${selected.name}'s sound, keep its parts`}
            aria-label={`Use ${preset.name} for ${selected.name}`}
            className={`${btn} border-orange-400/60 text-orange-300 hover:bg-orange-500/10`}>⇄ Use for {selected.name}</button>
        )}
        {!preset.builtin && (
          <button type="button" onClick={() => onDelete(preset)} disabled={busy}
            aria-label={`Delete ${preset.name}`}
            className={`${btn} ml-auto border-blood/60 text-blood hover:bg-blood/10`}>Delete</button>
        )}
      </div>
    </li>
  )
}

export default function Library({
  open, onOpen, onClose, library, loading, arr, selected, user, onLogin,
  onPreview, onAdd, onApply, onDelete, onRefresh,
}) {
  const [query, setQuery] = useState('')
  const [role, setRole] = useState('all')
  const [source, setSource] = useState('all')
  const [busyId, setBusyId] = useState(null)
  const searchRef = useRef(null)

  useEffect(() => {
    if (!open) return undefined
    searchRef.current?.focus()
    const onKey = (e) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open, onClose])

  const items = useMemo(() => {
    const all = [...(library?.user ?? []), ...(library?.builtin ?? [])]
    const q = query.trim().toLowerCase()
    return all.filter((p) =>
      (source === 'all' || (source === 'user' ? !p.builtin : p.builtin))
      && (role === 'all' || p.role === role)
      && (!q || `${p.name} ${p.description} ${p.instrument}`.toLowerCase().includes(q)))
  }, [library, query, role, source])

  const run = (fn) => async (preset) => {
    setBusyId(preset.id)
    try {
      await fn(preset)
    } finally {
      setBusyId(null)
    }
  }

  const mine = library?.user?.length ?? 0
  const where = library?.storage === 'supabase' ? 'in Supabase' : 'in backend/cache (Supabase not set up)'
  const storage = user ? `Signed in as ${user.username}. Your presets are private, saved ${where}.` : `Presets are saved ${where}.`

  return (
    <>
      {!open && (
        <button
          type="button" onClick={onOpen} aria-expanded={false} aria-controls="library-panel"
          className="fixed left-0 top-1/2 z-30 -translate-y-1/2 rounded-r-lg border border-l-0 border-spirit/50 bg-tomb px-2 py-4 text-xs font-bold uppercase tracking-widest text-spirit shadow-lg hover:bg-slab focus-visible:outline-2 focus-visible:outline-ecto"
          style={{ writingMode: 'vertical-rl' }}
        >
          📚 Library
        </button>
      )}

      {open && <div className="fixed inset-0 z-30 bg-crypt/60" onClick={onClose} aria-hidden="true" />}

      <aside
        id="library-panel" aria-label="Sound library" aria-hidden={!open}
        className={`fixed inset-y-0 left-0 z-40 flex w-96 max-w-[90vw] flex-col border-r border-spirit/40 bg-tomb shadow-2xl transition-transform duration-200 motion-reduce:transition-none ${
          open ? 'translate-x-0' : '-translate-x-full'
        }`}
        inert={!open}
      >
        <div className="flex items-center justify-between border-b border-spirit/20 p-4">
          <h2 className="text-sm font-bold uppercase tracking-widest text-spirit">Sound library</h2>
          <button type="button" onClick={onClose} aria-label="Close library"
            className="rounded border border-spirit/40 px-2 text-bone/70 hover:border-spirit focus-visible:outline-2 focus-visible:outline-ecto">✕</button>
        </div>

        <div className="space-y-2 border-b border-spirit/20 p-4">
          <label htmlFor="lib-search" className="sr-only">Search presets</label>
          <input id="lib-search" ref={searchRef} value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search sounds…"
            className="w-full rounded border border-spirit/40 bg-crypt px-3 py-1.5 text-sm placeholder:text-bone/30 focus-visible:outline-2 focus-visible:outline-ecto" />
          <div className="flex gap-1" role="group" aria-label="Source">
            {SOURCES.map(([id, label]) => (
              <button key={id} type="button" aria-pressed={source === id} onClick={() => setSource(id)}
                className={`rounded-full border px-2 py-0.5 text-[11px] focus-visible:outline-2 focus-visible:outline-ecto ${
                  source === id ? 'border-ecto bg-ecto/15 text-ecto' : 'border-spirit/40 text-bone/70'}`}>
                {label}{id === 'user' && ` (${mine})`}
              </button>
            ))}
          </div>
          <div className="flex flex-wrap gap-1" role="group" aria-label="Role">
            {ROLES.map((r) => (
              <button key={r} type="button" aria-pressed={role === r} onClick={() => setRole(r)}
                className={`rounded-full border px-2 py-0.5 text-[11px] capitalize focus-visible:outline-2 focus-visible:outline-ecto ${
                  role === r ? 'border-spirit bg-spirit/20 text-spirit' : 'border-spirit/30 text-bone/60'}`}>
                {r}
              </button>
            ))}
          </div>
          {selected && (
            <p className="text-[11px] text-orange-300">Selected: {selected.name}. Use ⇄ to swap its sound and keep its parts.</p>
          )}
        </div>

        <div className="flex-1 overflow-y-auto p-4">
          {library?.error && (
            <p className="mb-3 rounded border border-blood/40 bg-blood/10 p-2 text-[11px] text-blood" role="alert">
              {library.error}{' '}
              <button type="button" onClick={onRefresh} className="underline">Retry</button>
            </p>
          )}
          {loading && !library && <p className="text-xs text-bone/50">Opening the crypt…</p>}
          {!user && (
            <div className="mb-3 rounded border border-spirit/40 bg-spirit/10 p-2 text-[11px] text-bone/80">
              <p>Log in to save your own sounds and see them on any device.</p>
              <button type="button" onClick={onLogin}
                className="mt-1 rounded border border-spirit px-2 py-0.5 font-bold text-spirit hover:bg-spirit/10 focus-visible:outline-2 focus-visible:outline-ecto">
                Log in or sign up
              </button>
            </div>
          )}
          {library && items.length === 0 && (
            <p className="text-xs text-bone/50">
              {source === 'user' && !user
                ? 'Your presets appear here once you log in.'
                : source === 'user' && mine === 0
                  ? 'No saved presets yet. Click an instrument in your beat, shape its sound, then press "Save sound to library" in the Inspector.'
                  : 'Nothing matches.'}
            </p>
          )}
          <ul className="space-y-2">
            {items.map((p) => (
              <PresetRow key={p.id} preset={p} arr={arr} selected={selected} busy={busyId === p.id}
                onPreview={run(onPreview)} onAdd={run(onAdd)} onApply={run(onApply)} onDelete={run(onDelete)} />
            ))}
          </ul>
        </div>

        <p className="border-t border-spirit/20 p-3 text-[10px] text-bone/40">{storage}</p>
      </aside>
    </>
  )
}
